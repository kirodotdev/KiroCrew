/**
 * The Decisions card's scope switches past the tool-argument one: the whole-transcript
 * scope on compaction.keep, the recalled-memory scope on memory.recall and the evidence
 * scope on nudge.wake, plus what a scope write does while it is in flight, when it is
 * refused and beside the main switch. Split from decisionsCard.test.tsx, which keeps the
 * main switch and the tool-argument switch; the fixtures both files use are in
 * src/test/decisionsCardTestUtils.tsx.
 *
 * The describes keep their decisionsCard.test.tsx order and install no hooks, so the
 * `saveDecisionsScope` spy and its calls carry from one describe to the next.
 */
import { describe, it, expect, vi } from 'vitest'
import { screen, cleanup, waitFor } from '@testing-library/react'

import { api, type DecisionsConsentData } from '../../api/client'
import {
  renderSection,
  decisionsSwitch,
  ENDPOINT,
  pointsOf,
  consentOf,
  pointRow,
  openPoint,
  SCOPE_SWITCH,
  toolArgsSwitch,
  DERIVE_ON_CONFIG,
  stubGateway,
  stubHostedProvider,
} from '../../test/decisionsCardTestUtils'
import { namedCeiling } from '../../test/namedCeiling'
import en from '../../i18n/locales/en.manual.json'
// DecisionsCard loads these two panes with React.lazy. decisionsCard.test.tsx's main-switch
// cases load them before any case there opens a scope panel; importing them here gives the
// cases below the same warm start, instead of a first case that loads a cold chunk inside
// a 1000 ms waitFor.
import './DecisionsPointPanel'
import './DecisionsProviderPicker'

/**
 * Ceiling for a point's panel to draw. DecisionsCard renders it through the React.lazy
 * DecisionsPointPanel boundary, so its content appears once that chunk has resolved and
 * the Suspense fallback has been replaced.
 */
const POINT_PANEL_DRAWS = namedCeiling('POINT_PANEL_DRAWS', 5000)

/**
 * Ceiling for the main switch to leave its loading hold. The card holds it until the
 * config read and the consent read have both landed, and a point's panel needs only the
 * consent read, so an open panel does not show that the config read is done.
 */
const MAIN_SWITCH_FREE = namedCeiling('MAIN_SWITCH_FREE', 5000)

/**
 * Ceiling for the line that names who gets a text to say what the provider read answered. The
 * read is a query of its own, so the switch can be on screen first; after a scope write it is
 * the last of a chain: the save, the refetch of three reads, the render.
 */
const PROVIDER_READ_DRAWS = namedCeiling('PROVIDER_READ_DRAWS', 5000)

/** The point that carries each scope, for a test that needs to reach its switch. */
const SCOPE_POINT: Record<string, string> = {
  // A request scope rather than the point's own: drawn on the model-routing panel.
  tool_args: "Model for the turn's difficulty",
  compaction: 'Which tool calls a compaction would keep (measured only)',
  memory_text: 'Which recalled memories reach the prompt',
  nudge_evidence: 'Quiet check-ins: wake or skip',
  desktop_text: 'Voice: speech meant for Kiro Crew',
  desktop_app_text: 'Desktop: short tasks done fast',
  browser: 'Browser steps: pick and check',
}

type ScopeName = 'tool_args' | 'compaction' | 'memory_text' | 'nudge_evidence' | 'desktop_text' | 'desktop_app_text' | 'browser'

/**
 * Open the panel that owns a scope and hand back its switch.
 *
 * Every scope switch lives on its own point's panel, and one panel renders at a
 * time, so a test cannot reach two scopes at once and must say which point it means.
 * That is the shape itself, not an accident of it: the switch is the OK for THAT
 * point, and drawing it beside the main switch is what made it ambiguous.
 */
async function openScope(scope: ScopeName) {
  await waitFor(() => {
    expect(pointRow(SCOPE_POINT[scope])).toBeInTheDocument()
  })
  openPoint(SCOPE_POINT[scope])
  return await waitFor(
    () => screen.getByRole('switch', { name: SCOPE_SWITCH[scope] }),
    POINT_PANEL_DRAWS,
  )
}

/**
 * Open a scope's own panel and report whether its switch is there.
 *
 * The absence half of `openScope`, and it has to open the panel for the answer to
 * mean anything: one panel renders at a time, so "the switch is not on screen" is
 * true of every point that is not selected, whatever the card would draw for THIS
 * one. A test asserting absence without opening the panel passes on a card that
 * offers the switch with consent withheld.
 */
async function scopeSwitchOnPanel(scope: ScopeName) {
  await waitFor(() => {
    expect(pointRow(SCOPE_POINT[scope])).toBeInTheDocument()
  })
  openPoint(SCOPE_POINT[scope])
  await waitFor(
    () => {
      expect(screen.getByTitle(/logged as/i)).toBeInTheDocument()
    },
    POINT_PANEL_DRAWS,
  )
  return screen.queryByRole('switch', { name: SCOPE_SWITCH[scope] })
}

/** The whole-transcript consent switch, on `compaction.keep`'s own panel. */
const compactionSwitch = () => screen.getByRole('switch', { name: SCOPE_SWITCH.compaction })

/** The recalled-memory consent switch, on `memory.recall`'s own panel. */
const memoryTextSwitch = () => screen.getByRole('switch', { name: SCOPE_SWITCH.memory_text })

describe('the whole-transcript consent scope', () => {
  it('is not drawn on its own panel while the main switch is off', async () => {
    // With consent withheld nothing is sent at all, so a second egress control would
    // describe a state that cannot happen -- and the gateway refuses the write anyway.
    //
    // The panel is OPENED before asserting absence. Without that, the assertion is
    // true of any point that is not the selected one, so it would pass on a card that
    // offered the switch with consent withheld -- which is the defect it names.
    stubGateway({ enabled: false })
    renderSection()
    expect(await scopeSwitchOnPanel('compaction')).toBeNull()
    // The row itself is still there: a point a reader cannot use is what the card
    // exists to explain.
    expect(pointRow(SCOPE_POINT.compaction)).toBeInTheDocument()
  })

  it('is not drawn on its own panel while the address moved out from under consent', async () => {
    // The switch is recorded-on here and still must not be offered: nothing is being
    // sent, so granting a wider category would be a control over an egress that is not
    // happening, and the route answers 409 for it.
    stubGateway(
      consentOf(true, {
        endpoint: ENDPOINT,
        configured_endpoint: 'https://proxy.example/v1/systemone',
        permits: false,
        compaction: true,
      }),
    )
    renderSection()
    expect(await scopeSwitchOnPanel('compaction')).toBeNull()
  })

  it('draws OFF for a consent recorded before the scope existed', async () => {
    // The whole point of a third leaf: an owner who consented to sending, and even to
    // tool arguments, has not consented to a whole transcript. Asserted one panel at a
    // time, because each switch is the OK for its own point.
    stubGateway(consentOf(true, { tool_args: true }), DERIVE_ON_CONFIG)
    renderSection()
    expect((await openScope('tool_args')).getAttribute('aria-checked')).toBe('true')
    expect((await openScope('compaction')).getAttribute('aria-checked')).toBe('false')
  })

  it('draws ON when the keystone recorded it', async () => {
    stubGateway(consentOf(true, { compaction: true }))
    renderSection()
    expect((await openScope('compaction')).getAttribute('aria-checked')).toBe('true')
  })

  it('grants the scope through the consent route, naming only its own field', async () => {
    stubGateway({ enabled: true })
    const scope = vi
      .spyOn(api, 'saveDecisionsScope')
      .mockResolvedValue(consentOf(true, { compaction: true }))
    const save = vi.spyOn(api, 'saveDecisionsConsent')
    renderSection()
    const sw = await openScope('compaction')
    sw.click()
    await waitFor(() => {
      // ONE field, and no endpoint echo: every other scope is omitted, which is what
      // preserves it, and echoing an address is a review this switch is not.
      expect(scope).toHaveBeenCalledWith('compaction', true, ENDPOINT)
    })
    // And the switch that means consent itself is untouched.
    expect(save).not.toHaveBeenCalled()
  })

  it('revokes it with an explicit false rather than by omission', async () => {
    stubGateway(consentOf(true, { compaction: true }))
    const scope = vi.spyOn(api, 'saveDecisionsScope').mockResolvedValue(consentOf(true))
    renderSection()
    const sw = await openScope('compaction')
    expect(sw.getAttribute('aria-checked')).toBe('true')
    sw.click()
    await waitFor(() => {
      // An explicit false: omission PRESERVES a scope, so a revoke has to be written.
      expect(scope).toHaveBeenCalledWith('compaction', false, ENDPOINT)
    })
  })

  it('names the point on its own panel, as the decision log spells it', async () => {
    stubGateway(consentOf(true, { compaction: true }))
    renderSection()
    await openScope('compaction')
    // The identifier a reader greps the decision log for, on the panel for the point
    // it belongs to.
    expect(screen.getByTitle('logged as compaction.keep')).toBeInTheDocument()
    cleanup()
    // And a gateway that does not ship the point names it nowhere: the card holds a
    // label per id and no list of its own, so the row and the identifier both go.
    stubGateway(
      consentOf(true, {
        points: pointsOf(true).filter(row => row.id !== 'compaction.keep'),
      }),
    )
    renderSection()
    await waitFor(() => {
      expect(screen.getByTitle('logged as skills.select')).toBeInTheDocument()
    })
    expect(screen.queryByTitle('logged as compaction.keep')).toBeNull()
    expect(
      screen.queryByRole('tab', { name: /Which tool calls a compaction would keep/i }),
    ).toBeNull()
  })

  it('says the compaction itself is unchanged', async () => {
    // A switch that read as "better compaction" would be a promise this build does
    // not keep: nothing is applied, and the answer is a line on a notice.
    stubGateway({ enabled: true })
    renderSection()
    await openScope('compaction')
    const rendered = document.body.textContent ?? ''
    expect(rendered).toContain('It is a measurement')
    expect(rendered).toContain('Tool OUTPUT is never sent')
  })
})

describe('the whole-transcript scope reports its own in-flight and failed states', () => {
  /**
   * Both are about THIS PR's switch. A scope PUT carries `enabled: true` — the scope is
   * only meaningful while the seam is on — so a scope flip followed immediately by a
   * main switch OFF is two concurrent writes to one keystone, and the scope one
   * landing second restores consent the owner just revoked. And a refused scope write is
   * otherwise silent: the switch snaps back on the refetch with nothing saying why.
   *
   * The FREEZE is asserted for both scopes, because it is one hazard rather than one per
   * scope and the main switch's condition is this row's own. The tool-argument switch's
   * error surface is still not asserted here: that switch shipped before this one, and
   * #12492 is fixing the server side for every scope at once.
   */
  const heldSave = () => {
    let release: (v: DecisionsConsentData) => void = () => {}
    const promise = new Promise<DecisionsConsentData>(resolve => { release = resolve })
    return { promise, release: () => release(consentOf(true)) }
  }

  it('freezes the main switch while the scope write is in flight', async () => {
    stubGateway(consentOf(true))
    const held = heldSave()
    vi.spyOn(api, 'saveDecisionsScope').mockReturnValue(held.promise)
    renderSection()
    const sw = await openScope('compaction')
    await waitFor(
      () => {
        expect(decisionsSwitch().getAttribute('aria-disabled')).not.toBe('true')
      },
      MAIN_SWITCH_FREE,
    )
    sw.click()
    await waitFor(() => {
      expect(decisionsSwitch().getAttribute('aria-disabled')).toBe('true')
    })
    held.release()
    await waitFor(() => {
      expect(decisionsSwitch().getAttribute('aria-disabled')).not.toBe('true')
    })
  })

  it('freezes the main switch while the TOOL-ARGUMENT scope write is in flight too', async () => {
    // Same hazard, other scope: a condition that named only one of the two covered part
    // of its own subject.
    stubGateway(consentOf(true), DERIVE_ON_CONFIG)
    const held = heldSave()
    vi.spyOn(api, 'saveDecisionsScope').mockReturnValue(held.promise)
    renderSection()
    const sw = await openScope('tool_args')
    await waitFor(
      () => {
        expect(decisionsSwitch().getAttribute('aria-disabled')).not.toBe('true')
      },
      MAIN_SWITCH_FREE,
    )
    sw.click()
    await waitFor(() => {
      expect(decisionsSwitch().getAttribute('aria-disabled')).toBe('true')
    })
    held.release()
    await waitFor(() => {
      expect(decisionsSwitch().getAttribute('aria-disabled')).not.toBe('true')
    })
  })

  it('says so when the scope write is refused, rather than reverting in silence', async () => {
    stubGateway(consentOf(true))
    vi.spyOn(api, 'saveDecisionsScope').mockRejectedValue(new Error('dashboard owner required'))
    renderSection()
    const sw = await openScope('compaction')
    sw.click()
    await waitFor(() => {
      expect(screen.getByTestId('decisions-save-error')).toBeInTheDocument()
    })
    // The stored value is what the switch shows: the refused write did not take.
    expect(sw.getAttribute('aria-checked')).toBe('false')
  })

  it('draws no error while the write is merely in flight', async () => {
    stubGateway(consentOf(true))
    const held = heldSave()
    vi.spyOn(api, 'saveDecisionsScope').mockReturnValue(held.promise)
    renderSection()
    const sw = await openScope('compaction')
    sw.click()
    await waitFor(() => {
      expect(decisionsSwitch().getAttribute('aria-disabled')).toBe('true')
    })
    expect(screen.queryByTestId('decisions-save-error')).toBeNull()
    held.release()
  })
})

describe('the recalled-memory scope switch', () => {
  it('is not offered while the main switch is off', async () => {
    // Off, nothing is sent at all, so a second egress control would describe a
    // state that cannot happen.
    stubGateway({ enabled: false })
    renderSection()
    await waitFor(() => {
      expect(decisionsSwitch()).toBeInTheDocument()
    })
    expect(screen.queryByRole('switch', { name: /snippets of recalled memories/i })).toBeNull()
  })

  it('appears unchecked once consent is on, for a keystone that never recorded it', async () => {
    // The state every install consented before this scope existed is in: sending is
    // allowed, recalled-memory text is not, and the card must draw exactly that
    // rather than inferring the scope from the main switch.
    stubGateway({ enabled: true })
    renderSection()
    await openScope('memory_text')
    expect(memoryTextSwitch().getAttribute('aria-checked')).toBe('false')
  })

  it('reflects a recorded scope', async () => {
    stubGateway(consentOf(true, { memory_text: true }))
    renderSection()
    await openScope('memory_text')
    await waitFor(() => {
      expect(memoryTextSwitch().getAttribute('aria-checked')).toBe('true')
    })
  })

  it('is not granted by the tool-argument scope', async () => {
    // Two independent decisions. A card that read one switch off the other would
    // show a consent the owner never gave.
    stubGateway(consentOf(true, { tool_args: true }), DERIVE_ON_CONFIG)
    renderSection()
    await openScope('tool_args')
    await waitFor(() => {
      expect(toolArgsSwitch().getAttribute('aria-checked')).toBe('true')
    })
    // Each scope's switch is on its OWN point's panel, so the second answer is read
    // where it lives rather than beside the first.
    await openScope('memory_text')
    expect(memoryTextSwitch().getAttribute('aria-checked')).toBe('false')
  })

  it('grants the scope through the same consent route, naming only itself', async () => {
    stubGateway({ enabled: true })
    const scopeSave = vi.spyOn(api, 'saveDecisionsScope').mockResolvedValue(
      consentOf(true, { memory_text: true }),
    )
    renderSection()
    await openScope('memory_text')
    memoryTextSwitch().click()
    await waitFor(() => {
      // ONLY its own scope: naming the other would let this click grant or erase a
      // scope the owner did not touch, which the route's omission rule exists for.
      expect(scopeSave).toHaveBeenCalledWith('memory_text', true, ENDPOINT)
    })
  })

  it('revokes it with an explicit false rather than by omission', async () => {
    stubGateway(consentOf(true, { memory_text: true }))
    const scopeSave = vi.spyOn(api, 'saveDecisionsScope').mockResolvedValue(consentOf(true))
    renderSection()
    await openScope('memory_text')
    await waitFor(() => {
      expect(memoryTextSwitch().getAttribute('aria-checked')).toBe('true')
    })
    memoryTextSwitch().click()
    await waitFor(() => {
      expect(scopeSave).toHaveBeenCalledWith('memory_text', false, ENDPOINT)
    })
  })

  it('states what the extra data is, and what the decision can do with it', async () => {
    stubGateway({ enabled: true })
    renderSection()
    await openScope('memory_text')
    const body = document.body.textContent ?? ''
    expect(body).toContain('It can only remove them')
  })

  it('defers recalled-memory snippets to their own switch in the egress note', async () => {
    // The note is what a reader consents to, and it is drawn whether or not the
    // scope switches are. It names what the main switch sends and says every other
    // category, recalled-memory snippets included, waits for a switch of its own.
    // The two browser switches start on, so a line of their own says what they do
    // (decisionsCard.browserLine.test.tsx).
    stubGateway({ enabled: false })
    renderSection()
    await waitFor(() => {
      expect(screen.getByText(/sent over the internet to the decision model/i)).toBeInTheDocument()
    })
    // One short item for each thing that goes, so a reader sees what they agree to.
    expect([...screen.getByTestId('decisions-egress-list').querySelectorAll('li')].map(item => item.textContent)).toEqual([
      'Your chat messages',
      'Messages that others, such as scheduled jobs and other agents, send into your chats',
      "Your skills' names and descriptions",
    ])
    expect(screen.getByTestId('decisions-egress-stop').textContent).toBe(
      'Turn this off at any time to stop all of it. Data not listed here has its own switch or limit below.',
    )
  })
})

describe('a scope write and the main switch cannot interleave', () => {
  // The hole this closes: flip a scope, immediately turn the seam OFF, and the two
  // PUTs race. The disable lands first, the scope write lands second carrying
  // `enabled: true`, and consent is re-committed by a click that was about a scope —
  // the owner turned egress off and it came back on.

  it('says NOTHING about enabled on a scope write', async () => {
    // Not even the value the card holds. That value comes from a read, and a concurrent
    // revoking PUT makes it stale inside the window — writing it back would re-commit a
    // consent the owner had just withdrawn, from a click that was about a scope. Saying
    // nothing is the only shape that cannot, and the gateway preserves the recorded flag.
    stubGateway({ enabled: true })
    const scopeSave = vi.spyOn(api, 'saveDecisionsScope').mockResolvedValue(
      consentOf(true, { memory_text: true }),
    )
    const consentSave = vi.spyOn(api, 'saveDecisionsConsent')
    renderSection()
    await openScope('memory_text')
    memoryTextSwitch().click()
    await waitFor(() => {
      expect(scopeSave).toHaveBeenCalledWith('memory_text', true, ENDPOINT)
    })
    // The scope path must not reach the consent writer at all: that is the function
    // whose body carries `enabled`.
    expect(consentSave).not.toHaveBeenCalled()
  })

  it('freezes the MAIN switch while a scope write is in flight', async () => {
    // The other half: the interleave cannot be started, not merely made harmless.
    stubGateway({ enabled: true })
    let release = () => {}
    vi.spyOn(api, 'saveDecisionsScope').mockImplementation(
      () => new Promise(resolve => { release = () => resolve(consentOf(true, { memory_text: true })) }),
    )
    renderSection()
    await openScope('memory_text')
    memoryTextSwitch().click()
    await waitFor(() => {
      expect(decisionsSwitch().getAttribute('aria-disabled')).toBe('true')
    })
    release()
  })

  it('refuses the NEXT scope write while one scope write is in flight', async () => {
    // Two outstanding writes against one keystone resolve in an order the clicks did
    // not choose, and the route records the whole file under one lock. The invariant is
    // about the WRITE, not about two switches being on screen together: this card draws
    // one point's panel at a time, so the second scope is reached by opening its own
    // panel while the first write is still outstanding, and its switch must refuse.
    stubGateway(consentOf(true, { tool_args: true }), DERIVE_ON_CONFIG)
    let release = () => {}
    vi.spyOn(api, 'saveDecisionsScope').mockImplementation(
      () => new Promise(resolve => { release = () => resolve(consentOf(true, { tool_args: true })) }),
    )
    renderSection()
    await openScope('memory_text')
    memoryTextSwitch().click()
    const other = await openScope('tool_args')
    await waitFor(() => {
      expect(other.getAttribute('aria-disabled')).toBe('true')
    })
    release()
  })

  it('frees every switch again once the scope write settles', async () => {
    stubGateway({ enabled: true })
    vi.spyOn(api, 'saveDecisionsScope').mockResolvedValue(consentOf(true, { memory_text: true }))
    renderSection()
    await openScope('memory_text')
    memoryTextSwitch().click()
    await waitFor(() => {
      expect(decisionsSwitch().getAttribute('aria-disabled')).not.toBe('true')
    })
  })
})

describe('a refused scope write says so', () => {
  // The switch snaps back to the recorded value on the refetch, which on its own looks
  // like the click never landed. Each scope gets its OWN notice: two failures rendering
  // in one place would leave a reader unable to tell which write was refused.

  it('surfaces a refused tool-argument write, naming that switch', async () => {
    stubGateway({ enabled: true }, DERIVE_ON_CONFIG)
    vi.spyOn(api, 'saveDecisionsScope').mockRejectedValue(new Error('dashboard owner required'))
    renderSection()
    await openScope('tool_args')
    toolArgsSwitch().click()
    await waitFor(() => {
      expect(screen.getByTestId('decisions-save-error')).toBeInTheDocument()
    })
    expect(screen.getByTestId('decisions-save-error').textContent).toContain('Also send sub-agent tasks')
  })

  it('surfaces a refused recalled-memory write, naming that switch', async () => {
    stubGateway({ enabled: true })
    vi.spyOn(api, 'saveDecisionsScope').mockRejectedValue(new Error('dashboard owner required'))
    renderSection()
    await openScope('memory_text')
    memoryTextSwitch().click()
    await waitFor(() => {
      expect(screen.getByTestId('decisions-save-error')).toBeInTheDocument()
    })
    expect(screen.getByTestId('decisions-save-error').textContent).toContain('Also send snippets of recalled memories')
  })

  it('shows the saved value again when the gateway asks for a newer page', async () => {
    // What a tab opened before an upgrade does with the 409: it names the switch and reads
    // the record again, so the switch does not stay on as if the yes had been taken.
    stubGateway(consentOf(true))
    const refused = new Error('the description of this switch changed; reload the page')
    vi.spyOn(api, 'saveDecisionsScope').mockRejectedValue(Object.assign(refused, { status: 409, code: 'decisions_consent_disclosure_changed' }))
    renderSection()
    await openScope('memory_text')
    const reads = vi.mocked(api.getDecisionsConsent).mock.calls.length
    memoryTextSwitch().click()
    const notice = await screen.findByTestId('decisions-save-error', {}, POINT_PANEL_DRAWS)
    expect(notice.textContent).toContain('Also send snippets of recalled memories')
    expect(notice.textContent).toContain('It is showing the saved value again.')
    await waitFor(() => expect(vi.mocked(api.getDecisionsConsent).mock.calls.length).toBeGreaterThan(reads))
    expect(memoryTextSwitch().getAttribute('aria-checked')).toBe('false')
  })

  it('draws neither notice while both writes are healthy', async () => {
    stubGateway({ enabled: true })
    renderSection()
    await openScope('memory_text')
    expect(screen.queryByTestId('decisions-save-error')).toBeNull()
  })

  it('lists memory.recall among what Jev decides, once its scope is granted', async () => {
    // The list answers "what does Jev decide". It named the skill choice and the
    // compaction measurement and omitted the one point that changes what a TOOL
    // RETURNS, which understates the feature exactly where the reader is deciding
    // whether to grant it.
    stubGateway(consentOf(true, { memory_text: true }))
    renderSection()
    await openScope('memory_text')
    const text = document.body.textContent ?? ''
    expect(text).toContain('Which recalled memories reach the prompt')
    expect(screen.getByTitle('logged as memory.recall')).toBeInTheDocument()
  })

  it('reports memory.recall as needing your OK while its scope is not granted', async () => {
    // Without the scope the point is inert, and the card must not tell a reader the
    // decision happens. In a list that names every point the GATEWAY projects, that is
    // the row's STATUS rather than its absence: hiding the row would also hide the
    // switch that grants it, leaving a reader no way to reach the thing they are being
    // asked about.
    stubGateway(consentOf(true, { memory_text: false }))
    renderSection()
    const row = await waitFor(() => pointRow('Which recalled memories reach the prompt'))
    expect(row.textContent).toContain('Needs your OK')
    expect(row.textContent).not.toContain('Switched on')
  })

  it('defers every further category to its own switch without naming a count', async () => {
    // The note once said "Two further categories" while three scopes existed: a
    // count in the copy goes stale the moment a scope lands. The note now names no
    // number and no list, and points at the per-scope switches, which are the source
    // of truth; each scope's switch names its own category.
    stubGateway({ enabled: true }, DERIVE_ON_CONFIG)
    renderSection()
    await waitFor(() => {
      expect(screen.getByText(/sent over the internet to the decision model/i)).toBeInTheDocument()
    })
    const note = document.getElementById('decisions-egress-note')?.textContent ?? ''
    expect(note).toMatch(/own switch or limit below/)
    expect(note).not.toMatch(/\b(one|two|three|four|five) further/i)
    // The promise is "each category has its own switch", so every point that declares
    // a scope is pinned by name, and each one's panel must draw that switch. A scope
    // added, dropped or left without its switch fails here.
    const scoped = pointsOf(true)
      .filter(row => row.needs_scope !== null)
      .map(row => row.needs_scope)
      .sort()
    expect(scoped).toEqual(['browser', 'compaction', 'desktop_app_text', 'desktop_text', 'memory_text', 'nudge_evidence'])
    // The browser point's switch is pinned by its own describe at the end of this file.
    for (const scope of scoped.filter(s => s !== 'browser') as ScopeName[]) {
      expect(await openScope(scope)).toBeInTheDocument()
    }
    // And the one REQUEST scope, which no row names as its need: a sub-agent start's
    // routing question carries it, so the model-routing panel draws its switch.
    expect(await openScope('tool_args')).toBeInTheDocument()
  })

  it('says WHICH switch could not be saved', async () => {
    // "Could not save this switch" over three switches names none of them, and the
    // widest scope's notice does not even sit beside its own switch. Each notice
    // interpolates the label of the switch it belongs to.
    stubGateway({ enabled: true })
    vi.spyOn(api, 'saveDecisionsScope').mockRejectedValue(new Error('dashboard owner required'))
    renderSection()
    await openScope('memory_text')
    memoryTextSwitch().click()
    await waitFor(() => {
      expect(screen.getByTestId('decisions-save-error')).toBeInTheDocument()
    })
    const notice = screen.getByTestId('decisions-save-error').textContent ?? ''
    expect(notice).toContain('Also send snippets of recalled memories')
    expect(notice).not.toContain('this switch')
  })

  it('names the compaction switch on its own displaced notice', async () => {
    // This is the notice the naming exists for: it renders at the foot of the card,
    // away from the switch it reports on, so without the label a reader cannot tell
    // which of the three writes was refused.
    stubGateway({ enabled: true })
    vi.spyOn(api, 'saveDecisionsScope').mockRejectedValue(new Error('dashboard owner required'))
    renderSection()
    await openScope('compaction')
    compactionSwitch().click()
    await waitFor(() => {
      expect(screen.getByTestId('decisions-save-error')).toBeInTheDocument()
    })
    const notice = screen.getByTestId('decisions-save-error').textContent ?? ''
    expect(notice).toContain('Also send the conversation and tool-call inputs')
    expect(notice).not.toContain('this switch')
  })

  it('names only the scope that failed', async () => {
    // One rejected write must not light the other scope's notice.
    stubGateway({ enabled: true })
    vi.spyOn(api, 'saveDecisionsScope').mockRejectedValue(new Error('nope'))
    renderSection()
    await openScope('memory_text')
    memoryTextSwitch().click()
    await waitFor(() => {
      expect(screen.getByTestId('decisions-save-error')).toBeInTheDocument()
    })
    // One notice, and it names the scope that failed and not the one beside it.
    expect(screen.getByTestId('decisions-save-error').textContent).toContain('Also send snippets of recalled memories')
    expect(screen.getByTestId('decisions-save-error').textContent).not.toContain('Also send sub-agent tasks')
  })
})


describe("the wake judge's point on the card", () => {
  /* QA armed a loop against a gateway reporting `needs_scope=nudge_evidence
   * status=off` and saw a panel with no switch at all, so the scope could not be
   * granted from the dashboard and the feature was unreachable end to end. The
   * switch is drawn generically from the row's own `needs_scope`, so what these
   * assert is that every piece that lookup needs is registered: the scope's label,
   * its description, its granted position, and the point's plain-words name.
   */

  it('draws the nudge_evidence switch on the nudge.wake panel', async () => {
    stubGateway(consentOf(true))
    renderSection()
    const toggle = await openScope('nudge_evidence')
    expect(toggle).toBeInTheDocument()
    // Consent is on but this scope is withheld, which is the state an install that
    // consented before the scope existed is in.
    expect(toggle.getAttribute('aria-checked')).toBe('false')
  })

  it('shows the switch already on when the scope is granted', async () => {
    stubGateway(consentOf(true, { nudge_evidence: true }))
    renderSection()
    const toggle = await openScope('nudge_evidence')
    expect(toggle.getAttribute('aria-checked')).toBe('true')
  })

  it('names the point in plain words rather than as a raw id', async () => {
    stubGateway(consentOf(true))
    renderSection()
    await waitFor(() => {
      expect(pointRow(SCOPE_POINT.nudge_evidence)).toBeInTheDocument()
    })
    // The fallback is `POINT_NAME[id] ?? id`, so an unregistered point renders its
    // internal identifier to every visitor, every visit.
    expect(screen.queryByRole('tab', { name: /^nudge\.wake$/ })).not.toBeInTheDocument()
  })

  it('withholds the switch entirely while Decisions consent is off', async () => {
    stubGateway(consentOf(false))
    renderSection()
    expect(await scopeSwitchOnPanel('nudge_evidence')).toBeNull()
  })
})

describe("the desktop agent's addressee point on the card", () => {
  /* The hands-free desktop agent asks `voice.addressed` whether an utterance was
   * meant for it, and that point needs its own strict scope: what was heard near
   * the desktop can be people talking to each other, so it is never covered by a
   * yes given for any other category.
   */

  it('draws the desktop_text switch off on the voice.addressed panel', async () => {
    stubGateway(consentOf(true))
    renderSection()
    const toggle = await openScope('desktop_text')
    expect(toggle.getAttribute('aria-checked')).toBe('false')
  })

  it('shows the switch already on when the scope is granted', async () => {
    stubGateway(consentOf(true, { desktop_text: true }))
    renderSection()
    const toggle = await openScope('desktop_text')
    expect(toggle.getAttribute('aria-checked')).toBe('true')
  })

  it('saves the switch as the desktop_text scope', async () => {
    stubGateway(consentOf(true))
    const save = vi.spyOn(api, 'saveDecisionsScope').mockResolvedValue(consentOf(true, { desktop_text: true }))
    renderSection()
    const toggle = await openScope('desktop_text')
    toggle.click()
    await waitFor(() => {
      expect(save).toHaveBeenCalledWith('desktop_text', true, ENDPOINT)
    })
  })

  it('names the point in plain words rather than as a raw id', async () => {
    stubGateway(consentOf(true))
    renderSection()
    await waitFor(() => {
      expect(pointRow(SCOPE_POINT.desktop_text)).toBeInTheDocument()
    })
    expect(screen.queryByRole('tab', { name: /^voice\.addressed$/ })).not.toBeInTheDocument()
  })

  it('says on the row what leaves the machine, and keeps the rest in its tip', async () => {
    stubGateway(consentOf(true))
    renderSection()
    const toggle = await openScope('desktop_text')
    const description = document.getElementById(toggle.getAttribute('aria-describedby') ?? '')
    expect(description?.textContent).toBe("Sends what Kiro Crew hears, its last line and the front app's name. It may be other people talking.")
    const tip = toggle.closest('[data-setting-label]')?.querySelector('[data-settings-hint] button')
    expect(tip?.getAttribute('title')).toBe('Speech it does not take is never kept. When off, it takes only speech that says its name, or your first sentence within 8 seconds after it starts listening or replies.')
  })

  it('withholds the switch entirely while Decisions consent is off', async () => {
    stubGateway(consentOf(false))
    renderSection()
    expect(await scopeSwitchOnPanel('desktop_text')).toBeNull()
  })
})

/** The second receiver, named beside the switch whatever the decision model is. */
const AGENT = "The chat's agent may later get a short summary, which can quote the window."

describe("the desktop agent's fast runs on the card", () => {
  it('draws the switch off when only the speech scope is granted', async () => {
    stubGateway(consentOf(true, { desktop_text: true }))
    renderSection()
    const toggle = await openScope('desktop_app_text')
    expect(toggle.getAttribute('aria-checked')).toBe('false')
  })

  it('saves the switch as the desktop_app_text scope', async () => {
    stubGateway(consentOf(true))
    const save = vi.spyOn(api, 'saveDecisionsScope').mockResolvedValue(consentOf(true, { desktop_app_text: true }))
    renderSection()
    const toggle = await openScope('desktop_app_text')
    toggle.click()
    await waitFor(() => {
      expect(save).toHaveBeenCalledWith('desktop_app_text', true, ENDPOINT)
    })
  })

  it('says on the switch what it does, under it what is sent and where it stops, and in its tip what it never does', async () => {
    stubGateway(consentOf(true))
    renderSection()
    const toggle = await openScope('desktop_app_text')
    expect(toggle).toHaveAccessibleName('Do short desktop tasks without asking at each step')
    expect(screen.getByText('This needs your OK: turn on the switch below.')).toBeInTheDocument()
    const description = document.getElementById(toggle.getAttribute('aria-describedby') ?? '')
    // What goes, what never, where it stops; the password guard; who gets it; the keys. Each said once.
    await waitFor(() => expect([...(description?.querySelectorAll('span.block') ?? [])].map(block => block.textContent)).toEqual([
      "Sends your request, the app's name and the text of the window it works in, names and web addresses included, to the decision model. Never a screenshot. Stops before sending, buying, deleting or signing in.",
      'If Kiro Crew finds a password field in the window, the task stops before that text is sent.',
      `This text goes to the decision model at ${ENDPOINT}. Where that model runs could not be read. ${AGENT}`,
      `${SHARED_KEY} ${SHARED_LIMIT}`,
    ]), PROVIDER_READ_DRAWS)
    // The switch itself reads all of it out, both receivers included.
    expect(toggle).toHaveAccessibleDescription(expect.stringContaining(AGENT))
    const tip = toggle.closest('[data-setting-label]')?.querySelector('[data-settings-hint] button')
    expect(tip?.getAttribute('title')).toContain('If you ask to send, buy, delete or sign in, the agent does it as usual')
    // Read out for a screen reader, and one tab stop for a keyboard.
    expect(tip).toHaveAccessibleDescription(expect.stringContaining(`${COPY.decisions_desktop_app_text_hint_more} ${COPY.decisions_desktop_app_text_hint_password}`))
    ;(tip as HTMLElement).focus()
    expect(tip).toHaveFocus()
  })
})

describe('who gets the text of a fast desktop task', () => {
  const LOCAL = 'http://127.0.0.1:8745/v1/systemone'
  const PRESET = { id: 'local-a', name: 'Plumb-4B' }
  const TO = 'This text goes to the decision model chosen above: '
  it.each([
    ['the hosted model', ENDPOINT, { active: 'jev' }, `${TO}Jev, hosted by TypeSafe.`],
    ['a SageMaker endpoint', 'sagemaker://us-west-2/mine', { active: 'sagemaker' }, `${TO}Your SageMaker endpoint.`],
    ['a model an edition adds', 'edition://ours', { active: 'ours', entries: [{ id: 'ours', label: 'Ours, run by us' }] }, `${TO}Ours, run by us.`],
    ['an address set by hand', 'https://models.example/v1', { active: 'custom' }, `${TO}https://models.example/v1.`],
    ['a model the gateway runs here', LOCAL, { active: 'local-a', loopback: true }, "This text goes to the decision model chosen above: Plumb-4B, on the computer Kiro Crew runs on."],
    // It may be a tunnel, so the line does not say that the text stays there.
    ['a server here set by hand', LOCAL, { active: 'custom', loopback: true }, `Your own server at ${LOCAL} gets this text.`],
  ])('%s', async (_case, endpoint, provider, said) => {
    stubGateway(consentOf(true, { configured_endpoint: endpoint, endpoint, loopback: endpoint === LOCAL }))
    stubHostedProvider({ presets: [PRESET], configured_endpoint: endpoint, ...provider })
    renderSection()
    const toggle = await openScope('desktop_app_text')
    await waitFor(() => {
      const description = document.getElementById(toggle.getAttribute('aria-describedby') ?? '')
      expect(description?.querySelectorAll('span.block')[2]?.textContent).toBe(`${said} ${AGENT}`)
    }, PROVIDER_READ_DRAWS)
  })

  it('says that the place could not be read when the provider read failed, and nothing of staying local', async () => {
    stubGateway(consentOf(true, { configured_endpoint: LOCAL, endpoint: LOCAL, loopback: true }))
    renderSection()
    const toggle = await openScope('desktop_app_text')
    await waitFor(() => {
      const description = document.getElementById(toggle.getAttribute('aria-describedby') ?? '')
      expect(description?.querySelectorAll('span.block')[2]?.textContent).toBe(`This text goes to the decision model at ${LOCAL}. Where that model runs could not be read. ${AGENT}`)
    }, PROVIDER_READ_DRAWS)
  })

  it('forgets the name it had when a later read fails', async () => {
    stubGateway(consentOf(true))
    const read = stubHostedProvider()
    vi.spyOn(api, 'saveDecisionsScope').mockResolvedValue(consentOf(true))
    renderSection()
    const toggle = await openScope('desktop_app_text')
    const who = () => document.getElementById(toggle.getAttribute('aria-describedby') ?? '')?.querySelectorAll('span.block')[2]?.textContent
    await waitFor(() => expect(who()).toContain('Jev, hosted by TypeSafe'), PROVIDER_READ_DRAWS)
    read.mockRejectedValue(new Error('unreachable'))
    toggle.click()
    await waitFor(() => expect(who()).toContain('could not be read'), PROVIDER_READ_DRAWS)
    expect(who()).not.toContain('Jev')
  })

  it('asks for nothing while no model is chosen', async () => {
    stubGateway(consentOf(true, { configured_endpoint: 'none', permits: false }))
    stubHostedProvider({ active: 'none', configured_endpoint: 'none' })
    renderSection()
    expect(await scopeSwitchOnPanel('desktop_app_text')).toBeNull()
  })
})

describe("the desktop point's switch with an older gateway", () => {
  it('says nothing of keys, which that one can send whole, and still who gets the text', async () => {
    stubGateway(consentOf(true, { browser_sends: undefined }))
    renderSection()
    const toggle = await openScope('desktop_app_text')
    const description = document.getElementById(toggle.getAttribute('aria-describedby') ?? '')
    const blocks = [...(description?.querySelectorAll('span.block') ?? [])].map(block => block.textContent)
    expect(blocks).toHaveLength(3)
    expect(blocks[2]).toContain(ENDPOINT)
  })
})

describe("the browser point's two switches", () => {
  const BROWSER_POINT = 'Browser steps: pick and check'
  async function openBrowserPanel() {
    await waitFor(() => {
      expect(pointRow(BROWSER_POINT)).toBeInTheDocument()
    })
    openPoint(BROWSER_POINT)
    // flake-ok: waits behind DecisionsCard's React.lazy DecisionsPointPanel, which this file imports up front so the chunk is warm
    return await waitFor(() => screen.getByRole('switch', { name: SCOPE_SWITCH.browser }))
  }
  const imagesSwitch = () => screen.queryByRole('switch', { name: SCOPE_SWITCH.browser_images })

  it('draws outlines and screenshots ON by default once consent stands', async () => {
    cleanup()
    stubGateway(consentOf(true))
    renderSection()
    const outlines = await openBrowserPanel()
    expect(outlines.getAttribute('aria-checked')).toBe('true')
    expect(imagesSwitch()?.getAttribute('aria-checked')).toBe('true')
  })

  it('draws screenshots OFF for an explicit no', async () => {
    cleanup()
    stubGateway(consentOf(true, { browser_images: false }))
    renderSection()
    await openBrowserPanel()
    expect(imagesSwitch()?.getAttribute('aria-checked')).toBe('false')
  })

  it('offers no screenshot switch while outlines are off', async () => {
    cleanup()
    stubGateway(consentOf(true, { browser: false }))
    renderSection()
    const outlines = await openBrowserPanel()
    expect(outlines.getAttribute('aria-checked')).toBe('false')
    expect(imagesSwitch()).toBeNull()
  })

  it('revokes screenshots through the consent route with an explicit false', async () => {
    cleanup()
    stubGateway(consentOf(true))
    const scopeSave = vi
      .spyOn(api, 'saveDecisionsScope')
      .mockResolvedValue(consentOf(true, { browser_images: false }))
    renderSection()
    await openBrowserPanel()
    imagesSwitch()?.click()
    await waitFor(() => {
      expect(scopeSave).toHaveBeenCalledWith('browser_images', false, ENDPOINT)
    })
  })
})

describe('a refused configured model other surfaces still send to', () => {
  const LAYA_URL = 'http://127.0.0.1:8104/v1/systemone'
  const refusedLaya = (stillSending: unknown) => {
    stubGateway(consentOf(true, { configured_endpoint: LAYA_URL, endpoint: LAYA_URL, permits: false, withdrawn: true }))
    stubHostedProvider({
      active: 'laya',
      configured_endpoint: LAYA_URL,
      loopback: true,
      provider_permitted: { jev: true, laya: false },
      still_sending: stillSending,
    })
    renderSection()
  }

  it('names them under the refusal', async () => {
    cleanup()
    refusedLaya({ surfaces: ['slack'], unbound: true })
    const refusal = await screen.findByTestId('decisions-configured-refused', {}, MAIN_SWITCH_FREE)
    const line = screen.getByTestId('decisions-still-sending')
    expect(line.textContent).toBe(
      'Your messages are still sent to this model from Slack and anywhere else your administrator set no separate rules for. Turn off Decisions to stop.',
    )
    expect(refusal.nextElementSibling).toBe(line)
  })

  it('names them when the dashboard refuses the model by its models list', async () => {
    // The offers do not read the models list, so the model reads as allowed and no
    // refusal line is drawn; the gateway still names where it is sent from.
    cleanup()
    stubGateway(consentOf(true))
    stubHostedProvider({ provider_permitted: { jev: true }, still_sending: { surfaces: ['slack'], unbound: false } })
    renderSection()
    const line = await screen.findByTestId('decisions-still-sending', {}, MAIN_SWITCH_FREE)
    expect(line.textContent).toBe('Your messages are still sent to this model from Slack. Turn off Decisions to stop.')
    expect(screen.queryByTestId('decisions-configured-refused')).toBeNull()
    expect(screen.getAllByTestId('decisions-still-sending')).toHaveLength(1)
  })

  it('leaves a refused hosted default to the picker', async () => {
    cleanup()
    stubGateway(consentOf(true))
    stubHostedProvider({ active: 'none', hosted_permitted: false, still_sending: { surfaces: ['slack'], unbound: false } })
    renderSection()
    const block = await screen.findByTestId('decisions-saved-refused', {}, MAIN_SWITCH_FREE)
    expect(screen.getAllByTestId('decisions-still-sending')).toHaveLength(1)
    expect(block.contains(screen.getByTestId('decisions-still-sending'))).toBe(true)
  })

  it('says nothing more when none does', async () => {
    cleanup()
    refusedLaya(null)
    await screen.findByTestId('decisions-configured-refused', {}, MAIN_SWITCH_FREE)
    expect(screen.queryByTestId('decisions-still-sending')).toBeNull()
  })

  it('drops the sentence once the switch withdraws the agreement', async () => {
    // The gateway computes still_sending only while consent permits the endpoint, so
    // withdrawing it must refetch the provider read, not leave the old answer on screen.
    cleanup()
    let withdrawn = false
    stubGateway(consentOf(true, { configured_endpoint: LAYA_URL, endpoint: LAYA_URL }))
    vi.spyOn(api, 'getDecisionsConsent').mockImplementation(() =>
      Promise.resolve(
        withdrawn
          ? consentOf(false, { configured_endpoint: LAYA_URL })
          : consentOf(true, { configured_endpoint: LAYA_URL, endpoint: LAYA_URL }),
      ),
    )
    const provider = stubHostedProvider()
    provider.mockImplementation(() =>
      Promise.resolve({
        presets: [],
        active: 'laya',
        configured_endpoint: LAYA_URL,
        loopback: true,
        hosted_permitted: true,
        local_permitted: true,
        sagemaker_available: true,
        sagemaker_permitted: true,
        provider_permitted: { jev: true, laya: false },
        still_sending: withdrawn ? null : { surfaces: ['slack'], unbound: true },
      } as never),
    )
    vi.spyOn(api, 'saveDecisionsConsent').mockImplementation(() => {
      withdrawn = true
      return Promise.resolve(consentOf(false, { configured_endpoint: LAYA_URL }))
    })
    renderSection()
    await screen.findByTestId('decisions-still-sending', {}, MAIN_SWITCH_FREE)
    await waitFor(() => {
      expect(decisionsSwitch().getAttribute('aria-disabled')).not.toBe('true')
    }, MAIN_SWITCH_FREE)
    const readsBefore = provider.mock.calls.length
    decisionsSwitch().click()
    await waitFor(() => {
      expect(screen.queryByTestId('decisions-still-sending')).toBeNull()
    }, MAIN_SWITCH_FREE)
    expect(provider.mock.calls.length).toBeGreaterThan(readsBefore)
  })
})

/** The English the consent switches are written in, as the catalog holds it. */
const COPY = en.pages.developer.featurePreviewsTab as Record<string, string>

/** Said word for word by every point switch that sends free text. */
const SHARED_KEY = 'An API key or token in a known format is replaced, or its text is not sent.'
const SHARED_LIMIT = 'One that is split or cut short, or a password in plain words, may still be sent.'
const CATCH_ALL: Record<string, string> = {
  compaction: 'Anything in these texts can go, such as names and web addresses.',
  memory_text: 'Anything in these texts can go, such as names and web addresses.',
  nudge_evidence: 'Anything in these texts can go, such as names and web addresses.',
  browser: 'Anything in these texts can go, such as names, web addresses and what form fields hold.',
}

/** Every consent string a reader agrees to on this card, by catalog key. */
const CONSENT_KEYS = [
  'decisions_compaction_desc',
  'decisions_memory_text_desc',
  'decisions_nudge_evidence_desc',
  'decisions_nudge_evidence_desc_small',
  'decisions_nudge_evidence_own_small',
  'decisions_nudge_evidence_hint',
  'decisions_nudge_evidence_hint_small',
  'decisions_nudge_evidence_loop',
  'decisions_browser_desc',
  'decisions_browser_desc_fast',
  'decisions_browser_desc_limits',
  'decisions_text_limits',
  'decisions_text_keys',
  'decisions_browser_hint',
  'decisions_browser_images_desc',
  'decisions_browser_images_desc_summary',
  'decisions_history_desc',
  'decisions_egress',
  'decisions_egress_local',
  'decisions_egress_own',
  'decisions_egress_others',
  'decisions_egress_skills',
  'decisions_egress_local_use',
  'decisions_egress_stop',
  'decisions_egress_start_both',
  'decisions_egress_start_outlines',
  'decisions_egress_browser_off',
  'decisions_egress_start_none',
  'decisions_egress_agree_both',
  'decisions_egress_agree_outlines',
  'decisions_egress_agree_none',
  'decisions_egress_after_agreeing',
  'decisions_egress_unsampled',
  'decisions_egress_images_if_taken',
  'decisions_egress_not_running',
  'decisions_browser_images_resume',
  'decisions_egress_on_both',
  'decisions_egress_on_outlines',
  'decisions_egress_on_no_images',
  'decisions_scope_lapsed_memory_text',
  'decisions_scope_lapsed_nudge_evidence',
  'decisions_browser_images_no_effect',
  'decisions_judge_lane_note',
  'decisions_judge_lane_note_every_loop',
  'decisions_judge_lane_note_on',
  'decisions_judge_lane_note_auto_on',
  'decisions_tool_args_desc',
  'decisions_point_refused',
  'decisions_points_refused',
]

/** The words that promise something is NOT sent. */
const NEGATIVE_WORDS = new Set(['never', 'not', 'nor', 'none', 'no', 'only'])

/**
 * The only negative promises the consent copy may make, word for word. A negative word
 * anywhere else in CONSENT_KEYS fails the scan below, so a new promise is a deliberate
 * line here, read against the code that has to keep it. What each switch SENDS is held
 * by `test/test_decisions_request_sources.py`, over captured requests.
 */
const ALLOWED_NEGATIVES: ReadonlyArray<{ keys: readonly string[]; phrase: string }> = [
  {
    keys: ['decisions_text_keys'],
    phrase: SHARED_KEY,
  },
  { keys: ['decisions_compaction_desc'], phrase: 'Tool OUTPUT is never sent, only how many characters it was.' },
  { keys: ['decisions_memory_text_desc'], phrase: 'It can only remove them, never add one or reorder them' },
  {
    keys: ['decisions_browser_images_desc'],
    phrase: 'No screenshot is sent while a password field shows on the page or while you have taken over the browser.',
  },
  { keys: ['decisions_browser_images_desc'], phrase: 'a local model that {{productName}} runs for you gets none' },
  { keys: ['decisions_egress_start_outlines', 'decisions_egress_agree_outlines', 'decisions_egress_on_outlines'], phrase: 'but no screenshots' },
  { keys: ['decisions_judge_lane_note_every_loop'], phrase: 'stops this for loops with no conditions' },
  { keys: ['decisions_egress_images_if_taken'], phrase: 'Screenshots are sent only to a model that takes them.' },
  { keys: ['decisions_egress_on_no_images'], phrase: 'This model takes no screenshots.' },
  {
    keys: ['decisions_browser_images_no_effect'],
    phrase: 'This model takes no screenshots, so none is sent to it whether this is on or off.',
  },
  { keys: ['decisions_scope_lapsed_nudge_evidence'], phrase: 'a loop with no conditions may wake the assistant on every check' },
  { keys: ['decisions_nudge_evidence_hint'], phrase: 'loops with no wake or quiet conditions of their own' },
  { keys: ['decisions_nudge_evidence_desc_small'], phrase: 'For loops with no wake or quiet conditions of their own' },
  { keys: ['decisions_judge_lane_note_on'], phrase: 'a loop with no conditions of its own may wake the assistant on every check' },
  { keys: ['decisions_point_refused'], phrase: 'Your administrator does not allow this decision' },
  { keys: ['decisions_points_refused'], phrase: 'Your administrator does not allow every decision below. Nothing is sent from dashboard chats for a row that reads “Not allowed”.' },
  { keys: ['decisions_egress_not_running'], phrase: 'This model is not answering at the set address, so nothing is sent to it now.' },
  { keys: ['decisions_egress_stop'], phrase: 'Data not listed here has its own switch or limit below.' },
  { keys: ['decisions_history_desc'], phrase: 'Tool output is never sent.' },
  { keys: ['decisions_tool_args_desc'], phrase: 'A task that matches a known key or token pattern is not sent.' },
]

/** Lower-case words: letters, digits and apostrophes kept, everything else a break. */
function words(text: string): string[] {
  let spaced = ''
  for (const ch of text.toLowerCase()) {
    const letter = ch !== ch.toUpperCase() || (ch >= '0' && ch <= '9') || ch === "'"
    spaced += letter ? ch : ' '
  }
  return spaced.split(' ').filter(Boolean)
}

/** Every start index of *phrase* in *text*, both as words. */
function startsOf(text: string[], phrase: string[]): number[] {
  const found: number[] = []
  for (let i = 0; i + phrase.length <= text.length; i++) {
    if (phrase.every((word, j) => text[i + j] === word)) found.push(i)
  }
  return found
}

describe('the consent copy makes only the negative promises listed here', () => {
  it.each(['compaction', 'memory_text', 'nudge_evidence', 'browser'] as const)(
    "the %s switch says what can still go, in the shared words",
    async (scope) => {
      cleanup()
      stubGateway(consentOf(true))
      renderSection()
      const toggle = await openScope(scope)
      const description = document.getElementById(toggle.getAttribute('aria-describedby') ?? '')?.textContent ?? ''
      // The watching loop's description is short, so its tip holds that sentence.
      const tip = toggle.closest('[data-setting-label]')?.querySelector('[data-settings-hint] button')?.getAttribute('title') ?? ''
      expect(scope === 'nudge_evidence' ? tip : description).toContain(CATCH_ALL[scope])
      expect(description).toContain(SHARED_KEY)
      expect(description).toContain(SHARED_LIMIT)
    },
  )

  it('has no negative word outside a listed phrase', () => {
    const unlisted: string[] = []
    const used = new Set<number>()
    for (const key of CONSENT_KEYS) {
      expect(COPY[key], key).toBeTruthy()
      const text = words(COPY[key])
      const covered = new Set<number>()
      ALLOWED_NEGATIVES.forEach((entry, index) => {
        if (!entry.keys.includes(key)) return
        const phrase = words(entry.phrase)
        for (const start of startsOf(text, phrase)) {
          used.add(index)
          for (let i = start; i < start + phrase.length; i++) covered.add(i)
        }
      })
      text.forEach((word, i) => {
        if (NEGATIVE_WORDS.has(word) && !covered.has(i)) {
          unlisted.push(`${key}: "${text.slice(Math.max(0, i - 4), i + 5).join(' ')}"`)
        }
      })
    }
    expect(unlisted).toEqual([])
    // A phrase taken out of the copy takes its entry with it.
    expect(ALLOWED_NEGATIVES.map((_entry, index) => index).filter((index) => !used.has(index))).toEqual([])
  })
})
