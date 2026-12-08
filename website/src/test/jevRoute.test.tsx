/**
 * When the picker offers `Auto (decision model)`, and when it reads as selected.
 *
 * Both authorization paths are asserted as fail-closed. The endpoint lane uses the
 * owner's `permits`; the small-model lane uses the server's effective `model.route`
 * point status. The fleet's `decisions_enabled` answer and a live slot still bind
 * both. These reads are presentation, not enforcement; the gate and runner re-check
 * authorization before routing.
 *
 * The selected-state half matters just as much: a routed slot stores `model: 'auto'`,
 * so a picker highlighting on the model alone would tick the Auto row and name a
 * behaviour the session does not have.
 */
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'

import { render, screen, cleanup } from '@testing-library/react'
import { describe, it, expect, afterEach } from 'vitest'

import ModelDropdownList from '../components/ModelDropdownList'
import { ModelChip } from '../components/chat-input/ContextShelf'

import {
  isUnpinnedModel,
  JEV_ROUTE_MODEL,
  jevRouteJudge,
  jevRouteOffered,
  jevRouteShownModel,
  withJevRoute,
} from '../lib/jevRoute'

const LIST = [{ name: 'auto', description: '' }, { name: 'claude-opus-5', description: 'x' }]
const LABEL = 'let Jev judge each turn'

describe('jevRouteOffered', () => {
  const llmPoint = (status: string, lane: string, backend?: string) => ({
    id: 'model.route',
    status,
    lane,
    ...(backend === undefined ? {} : { backend }),
  })

  it('offers the endpoint lane when the fleet and endpoint permit it', () => {
    expect(
      jevRouteOffered(
        { decisions_enabled: true },
        { permits: true },
        true,
      ),
    ).toBe(true)
  })

  it('offers an active small-model lane on the slot backend', () => {
    expect(
      jevRouteOffered(
        { decisions_enabled: true },
        { permits: false, points: [llmPoint('active', 'llm', 'kas')] },
        true,
        'kas',
      ),
    ).toBe(true)
  })

  it('refuses an active small-model lane on another or unknown slot backend', () => {
    const consent = {
      permits: false,
      points: [llmPoint('active', 'llm', 'kas')],
    }
    expect(jevRouteOffered({ decisions_enabled: true }, consent, true, 'claude')).toBe(false)
    expect(jevRouteOffered({ decisions_enabled: true }, consent, true, undefined)).toBe(false)
  })

  it('refuses an off small-model lane even with endpoint consent', () => {
    expect(
      jevRouteOffered(
        { decisions_enabled: true },
        { permits: true, points: [llmPoint('off', 'llm')] },
        true,
      ),
    ).toBe(false)
  })

  it('uses endpoint consent when model.route names the endpoint lane', () => {
    for (const permits of [true, false]) {
      expect(
        jevRouteOffered(
          { decisions_enabled: true },
          { permits, points: [llmPoint('active', 'jev')] },
          true,
        ),
      ).toBe(permits)
    }
  })

  it('refuses an off or needs_scope endpoint-lane row even with endpoint consent', () => {
    for (const status of ['off', 'needs_scope', '']) {
      expect(
        jevRouteOffered(
          { decisions_enabled: true },
          { permits: true, points: [llmPoint(status, 'jev')] },
          true,
        ),
      ).toBe(false)
    }
  })

  it('keeps the consent-only check when model.route carries no lane', () => {
    expect(
      jevRouteOffered(
        { decisions_enabled: true },
        { permits: true, points: [{ id: 'model.route', status: 'off' }] },
        true,
      ),
    ).toBe(true)
  })

  it('refuses an off, unrelated, or absent model.route row without endpoint consent', () => {
    for (const points of [
      [llmPoint('off', 'llm')],
      [{ id: 'skills.select', status: 'active', lane: 'llm' }],
      [],
    ]) {
      expect(
        jevRouteOffered(
          { decisions_enabled: true },
          { permits: false, points },
          true,
        ),
      ).toBe(false)
    }
  })

  it('is refused when the fleet or lane authorization is missing, false, or not yet read', () => {
    // An absent field is an older gateway or a read that has not landed; neither
    // is permission.
    for (const consent of [
      undefined,
      {},
      { permits: false },
    ]) {
      expect(jevRouteOffered({ decisions_enabled: true }, consent, true)).toBe(false)
    }
    for (const cfg of [undefined, {}, { decisions_enabled: false }]) {
      expect(
        jevRouteOffered(cfg, { permits: true }, true),
      ).toBe(false)
      expect(
        jevRouteOffered(
          cfg,
          { permits: false, points: [llmPoint('active', 'llm', 'kas')] },
          true,
          'kas',
        ),
      ).toBe(false)
    }
  })

  it('is refused for a keystone consented to a different provider endpoint', () => {
    // The redirected-config state: the owner did consent, so `enabled` is true, but
    // the address recorded is not the one config names now and the gate refuses. A
    // surface reading `enabled` would offer the row and let the chip claim a routed
    // turn the backend declined -- which is exactly what `permits` folds in.
    expect(
      jevRouteOffered(
        { decisions_enabled: true },
        { enabled: true, permits: false } as {
          permits?: boolean
        },
        true,
      ),
    ).toBe(false)
  })

  it('reads only an exact `true` for the boolean answers', () => {
    // The gateway emits a real boolean and the gate accepts nothing else, so a
    // hand-edited "true" must not read as consent here either.
    expect(
      jevRouteOffered(
        { decisions_enabled: 1 as never },
        { permits: true },
        true,
      ),
    ).toBe(false)
    expect(
      jevRouteOffered(
        { decisions_enabled: true },
        { permits: 'true' as never },
        true,
      ),
    ).toBe(false)
  })
})

describe('isUnpinnedModel', () => {
  it("reads the owner's inherit row, whatever its case or padding", () => {
    // `auto` is the picker's inherit row and the value arrives from a client, so a
    // near-miss that read as a pin would turn the feature off for that session with
    // nothing said.
    for (const model of ['auto', 'AUTO', '  auto  ']) {
      expect(isUnpinnedModel(model)).toBe(true)
    }
  })

  it('reads a slot nobody has chosen for as pinned', () => {
    // `''` is not a choice to inherit, it is the absence of a choice, and the gate
    // cannot route it: the slot's first session backfills the provider's resolved
    // model into `slot.model` before the routing question is asked. Reading it as
    // unpinned is what made a brand-new chat's chip say `Auto (decision model)` while every
    // turn ran on the backend default, hiding the model that would answer.
    for (const model of ['', '   ', undefined]) {
      expect(isUnpinnedModel(model)).toBe(false)
    }
  })

  it('reads any named model as pinned, including the sentinel', () => {
    // The sentinel is resolved to `auto` at the top of the model handler, so a slot
    // still holding it is a bug; reading it as unpinned would hide that bug.
    for (const model of ['claude-opus-5', 'auto:jev', 'autopilot', 'auto-1']) {
      expect(isUnpinnedModel(model)).toBe(false)
    }
  })

  it('agrees with the gate that actually routes', () => {
    // The Python half is `_JEV_ROUTE_AUTO_MODELS` in `dashboard/chat_turn/decisions_hooks.py`. A
    // chip keyed off a different set would say `Auto` for a turn that routed, which
    // is the one thing this pair exists to prevent.
    const runner = readFileSync(
      join(__dirname, '../../../src/kiro_crew/dashboard/chat_turn/decisions_hooks.py'),
      'utf8',
    )
    expect(runner).toContain('_JEV_ROUTE_AUTO_MODELS = ("auto",)')
  })
})

// ChatPage composes owners under pages/chat/page/ (and its useChatPage* siblings), so
// the pins read the page and those owners.
const PAGES_DIR = join(__dirname, '../pages')
const OWNER_DIR = join(PAGES_DIR, 'chat', 'page')
const isSource = (f: string) => /\.tsx?$/.test(f) && !/\.test\./.test(f)
const chatPageSource = () => [
  readFileSync(join(PAGES_DIR, 'ChatPage.tsx'), 'utf-8'),
  ...readdirSync(OWNER_DIR).filter(isSource).sort().map(f => readFileSync(join(OWNER_DIR, f), 'utf-8')),
  ...readdirSync(PAGES_DIR).filter(f => /^useChatPage/.test(f) && isSource(f)).sort()
    .map(f => readFileSync(join(PAGES_DIR, f), 'utf-8')),
].join('\n')

describe('a picker with no live slot', () => {
  it('does not offer the row, and cannot hold the sentinel as a pending model', () => {
    // A pick made with no slot is HELD as the pending model and forwarded verbatim
    // into slot creation, which stores the id as given. So the sentinel would land in
    // the new slot's `model` — an id no provider serves — with routing off, which is
    // the one place `slot.model` must never reach. Both halves are pinned: the offer
    // needs a slot, and the holding branch resolves the sentinel even so.
    const cfg = { decisions_enabled: true }
    const consent = { permits: true }
    expect(jevRouteOffered(cfg, consent, false)).toBe(false)
    expect(jevRouteOffered(cfg, consent, true)).toBe(true)
    for (const rel of ['../pages/ChatPage.tsx', '../components/useChatPanePickers.ts']) {
      const source = rel === '../pages/ChatPage.tsx' ? chatPageSource() : readFileSync(join(__dirname, rel), 'utf-8')
      const offer = source.match(/jevRouteOffered\([\s\S]{0,300}?\)/)?.[0] || ''
      expect(offer, `${rel} offers Auto (decision model) without asking for a slot`).toMatch(/Slot,/)
      expect(offer, `${rel} offers routing without the slot backend`).toContain(
        'selectionCapabilitiesQ.data?.backend',
      )
      expect(source, `${rel} does not pass a slot key to the consent read`).toContain(
        'getDecisionsConsent()',
      )
    }
    // Held as nothing rather than as a resolved id: the create-value guard in
    // ChatPage.newSessionModel.test.ts admits only an explicit pick or an empty
    // string, and an omitted model is what lets the backend resolve the chain.
    const page = chatPageSource()
    expect(page, 'the no-slot branch holds the sentinel').toContain(
      "if (modelName === JEV_ROUTE_MODEL) { setPendingModel(''); return }",
    )
  })
})

describe('withJevRoute', () => {
  it('prepends the row beside Auto, which is its sibling', () => {
    const list = withJevRoute(LIST, true, LABEL, 'jev')
    expect(list.map(m => m.name)).toEqual([JEV_ROUTE_MODEL, 'auto', 'claude-opus-5'])
    expect(list[0].description).toBe(LABEL)
  })

  it('returns the SAME array when the row is not offered', () => {
    // Identity, not just equality: the caller passes the list through
    // unconditionally, and a fresh array every render would defeat the memo on
    // React Query's cached value.
    expect(withJevRoute(LIST, false, LABEL, 'jev')).toBe(LIST)
  })

  it('does not add the row twice', () => {
    const once = withJevRoute(LIST, true, LABEL, 'jev')
    expect(withJevRoute(once, true, LABEL, 'jev')).toBe(once)
  })

  it('is not a provider model id', () => {
    // No advertised id carries a colon, which is what keeps the sentinel outside
    // the model namespace; the prefix is `auto` so a client too old to know the
    // row reads it as the Auto it behaves like.
    expect(JEV_ROUTE_MODEL).toBe('auto:jev')
    expect(LIST.some(m => m.name === JEV_ROUTE_MODEL)).toBe(false)
  })
})

describe('jevRouteShownModel', () => {
  it('names the routed row for a routed slot, whatever the model says', () => {
    // A routed slot stores `auto`, so the model alone would tick the Auto row.
    expect(jevRouteShownModel('auto', { jev_route: true })).toBe(JEV_ROUTE_MODEL)
    expect(jevRouteShownModel('claude-opus-5', { jev_route: true })).toBe(JEV_ROUTE_MODEL)
  })

  it('leaves every other slot exactly as the display answer had it', () => {
    for (const slot of [undefined, {}, { jev_route: false }]) {
      expect(jevRouteShownModel('claude-opus-5', slot)).toBe('claude-opus-5')
      expect(jevRouteShownModel('auto', slot)).toBe('auto')
    }
  })

  it('reads only an exact `true`', () => {
    expect(jevRouteShownModel('auto', { jev_route: 1 as never })).toBe('auto')
  })
})

describe('the picker row', () => {
  afterEach(cleanup)

  it.each([
    ['llm', 'Auto (small model)', 'Let the small model on your provider judge each turn and run it on the model for that tier'],
    ['jev', 'Auto (decision model)', 'Let the decision model judge each turn and run it on the model for that tier'],
  ] as const)('names the %s lane judge on the row and chip', (lane, label, description) => {
    const judge = jevRouteJudge({
      points: [{ id: 'model.route', status: 'active', lane }],
    })
    const routeDescription = judge === 'llm'
      ? 'Let the small model on your provider judge each turn and run it on the model for that tier'
      : 'Let the decision model judge each turn and run it on the model for that tier'
    render(
      <>
        <ModelDropdownList
          models={withJevRoute(LIST, true, routeDescription, judge)}
          activeModel={JEV_ROUTE_MODEL}
          onSelect={() => {}}
        />
        <ModelChip
          modelName="auto"
          modelIsJevRouted
          modelJevRouteJudge={judge}
          effortIsDefault={false}
          isRunning={false}
          shelfTiny={false}
          composerControl={() => null}
          modelChipPressedFromComposerRef={{ current: false }}
          onModelClick={() => {}}
        />
      </>,
    )
    expect(screen.getAllByText(label)).toHaveLength(2)
    expect(screen.getByText(description)).toBeInTheDocument()
    expect(screen.getByTestId('composer-model-chip')).toHaveAttribute('aria-label', description)
  })

  it('shows a label, never the wire id', () => {
    // The id exists so the gateway can recognise the choice; showing it would put
    // an internal spelling where a user expects a name.
    render(
      <ModelDropdownList
        models={withJevRoute(LIST, true, LABEL, 'jev')}
        activeModel={JEV_ROUTE_MODEL}
        onSelect={() => {}}
      />,
    )
    expect(screen.getByText('Auto (decision model)')).toBeInTheDocument()
    expect(screen.queryByText(JEV_ROUTE_MODEL)).toBeNull()
  })

  it('keeps every real model id verbatim, because that is what users match on', () => {
    render(<ModelDropdownList models={LIST} activeModel="auto" onSelect={() => {}} />)
    expect(screen.getByText('claude-opus-5')).toBeInTheDocument()
    expect(screen.getByText('auto')).toBeInTheDocument()
  })

  it('carries the id as an attribute, so a selector is not locale-dependent', () => {
    const { container } = render(
      <ModelDropdownList
        models={withJevRoute(LIST, true, LABEL, 'jev')}
        activeModel={JEV_ROUTE_MODEL}
        onSelect={() => {}}
      />,
    )
    const ids = [...container.querySelectorAll('[data-model-id]')].map(el => el.getAttribute('data-model-id'))
    expect(ids).toEqual([JEV_ROUTE_MODEL, 'auto', 'claude-opus-5'])
  })
})
