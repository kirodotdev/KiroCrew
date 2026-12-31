import { describe, expect, it } from 'vitest'
import { CASES, run, type Case, type DecidedBy, type Outcome, type Part, type Where } from './model'

/**
 * Each fixed case's outcome, where it stopped and the layer that decided, as the
 * rule table in docs/system-specs/modules/security.md § "How approvals work
 * explainer" states them. `row` is that table's case row.
 */
const EXPECTED: Record<string, { outcome: Outcome; where: Where; decidedBy: DecidedBy; end: Part; row: string }> = {
  'user-allow': { outcome: 'runs', where: 'ka', decidedBy: { kind: 'scope', scope: 'user' }, end: 'cupKaRun', row: '2' },
  hook: { outcome: 'card', where: 'crew', decidedBy: { kind: 'hookAsk', mode: 'trust_reads' }, end: 'card', row: '13' },
  orgdeny: { outcome: 'refused', where: 'ka', decidedBy: { kind: 'scope', scope: 'organization' }, end: 'cupKaRefused', row: '1, 10' },
  'orgask-oss': { outcome: 'runs', where: 'crew', decidedBy: { kind: 'mode', mode: 'trust' }, end: 'cupCrewRun', row: '8' },
  'orgask-lts': { outcome: 'card', where: 'crew', decidedBy: { kind: 'latch' }, end: 'card', row: '9' },
  'afm-safe': { outcome: 'runs', where: 'crew', decidedBy: { kind: 'afm' }, end: 'cupCrewRun', row: '14' },
  'afm-unsafe': { outcome: 'card', where: 'crew', decidedBy: { kind: 'latch' }, end: 'card', row: '15' },
  normal: { outcome: 'card', where: 'crew', decidedBy: { kind: 'mode', mode: 'normal' }, end: 'card', row: '4' },
}

describe('approval flow model: the fixed cases', () => {
  it('pins every case the section tells', () => {
    expect(CASES.length).toBeGreaterThan(0)
    for (const c of CASES) expect(EXPECTED[c.id], `no pinned outcome for case ${c.id}`).toBeDefined()
  })

  it.each(CASES.map(c => [c.id, c] as const))('%s ends where the rule table says', (id, c) => {
    const want = EXPECTED[id]
    const r = run(c)
    expect({ outcome: r.outcome, where: r.where, decidedBy: r.decidedBy, end: r.steps[r.steps.length - 1].part })
      .toEqual({ outcome: want.outcome, where: want.where, decidedBy: want.decidedBy, end: want.end })
  })

  it('never reaches Kiro Crew on a call Kiro Agent decided', () => {
    for (const c of CASES) {
      const r = run(c)
      const crewParts: Part[] = ['chute', 'latch', 'comb', 'sorter', 'press', 'selector']
      const reachedCrew = r.steps.some(s => crewParts.includes(s.part))
      expect(reachedCrew).toBe(r.where === 'crew')
    }
  })
})

describe('approval flow model: rule table rows', () => {
  const base: Case = { id: 't', tool: { label: 'write_app' }, rules: {}, mode: 'normal', edition: 'oss' }

  it('S4: an ask from any scope beats an allow from any scope', () => {
    const r = run({ ...base, rules: { user: 'allow', session: 'ask' }, mode: 'trust' })
    expect(r.where).toBe('crew')
    expect(r.outcome).toBe('runs')
  })

  it('S4: a deny from any scope beats everything', () => {
    const r = run({ ...base, rules: { user: 'allow', organization: 'ask', agent: 'deny' }, mode: 'yolo' })
    expect(r).toMatchObject({ outcome: 'refused', where: 'ka', decidedBy: { kind: 'scope', scope: 'agent' } })
  })

  it('S8: a Crew deny row refuses an ask even in YOLO', () => {
    const r = run({ ...base, tool: { label: 'write_app', sensitive: true }, mode: 'yolo' })
    expect(r).toMatchObject({ outcome: 'refused', where: 'crew', decidedBy: { kind: 'crewDenyRows' } })
  })

  it('S8: a Crew deny row does not see a call Kiro Agent allowed', () => {
    const r = run({ ...base, tool: { label: 'write_app', sensitive: true }, rules: { user: 'allow' } })
    expect(r).toMatchObject({ outcome: 'runs', where: 'ka' })
  })

  it('S9: a provable read runs in Normal mode', () => {
    const r = run({ ...base, tool: { label: 'write_app', read: true } })
    expect(r).toMatchObject({ outcome: 'runs', where: 'crew', decidedBy: { kind: 'readOnly' } })
  })

  it('S7 + S9: on LTS a person-only ask locks the read-only row too', () => {
    const r = run({ ...base, tool: { label: 'write_app', read: true }, rules: { administration: 'ask' }, mode: 'yolo', edition: 'lts' })
    expect(r).toMatchObject({ outcome: 'card', decidedBy: { kind: 'latch' } })
  })

  it('S10: a blocking hook refuses after the deny rows', () => {
    const r = run({ ...base, hook: 'block', mode: 'trust' })
    expect(r).toMatchObject({ outcome: 'refused', where: 'crew', decidedBy: { kind: 'hook' } })
  })

  it('S5: an unsure classifier verdict becomes a card under Approve for me', () => {
    const r = run({ ...base, mode: 'afm', classifier: 'unsure' })
    expect(r).toMatchObject({ outcome: 'card', where: 'crew' })
  })

  it('S5 + S7 + S9: a call marked unsafe is for a person, also a provable read', () => {
    const r = run({ ...base, tool: { label: 'write_app', read: true }, mode: 'afm', classifier: 'unsafe' })
    expect(r).toMatchObject({ outcome: 'card', where: 'crew', decidedBy: { kind: 'latch' } })
  })

  it('S12: Approve for me on LTS without a policy listing it behaves as Normal', () => {
    const r = run({ ...base, mode: 'afm', classifier: 'safe', edition: 'lts' })
    expect(r.mode).toBe('normal')
    expect(r).toMatchObject({ outcome: 'card', decidedBy: { kind: 'mode', mode: 'normal' } })
    const listed = run({ ...base, mode: 'afm', classifier: 'safe', edition: 'lts', ltsListsAfm: true })
    expect(listed).toMatchObject({ outcome: 'runs', decidedBy: { kind: 'afm' } })
  })

  it('S11: Trust reads does not approve a write', () => {
    const r = run({ ...base, mode: 'trust_reads' })
    expect(r.outcome).toBe('card')
  })
})
