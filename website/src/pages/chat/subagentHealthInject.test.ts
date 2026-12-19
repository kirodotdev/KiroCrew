import { describe, expect, it } from 'vitest'

import { INJECT_KIND_OPENS_TURN, injectOpensTurn, resolveInjectCard } from './RecoveryCard'

const NOTICE = '[Subagent health notice]\nSub-agent `a1b2c3d4` has had no output for 2m 05s and may be stuck.'

describe('a sub-agent health notice row', () => {
  it('draws as a gateway note, not as the person speaking', () => {
    const parsed = resolveInjectCard({ content: NOTICE, meta: { injectKind: 'subagent_health' } })

    expect(parsed).not.toBeNull()
    expect(parsed?.kind).toBe('generic')
    expect(parsed?.body).toBe(NOTICE)
  })

  it('opens a turn of its own, since it wakes the parent to decide', () => {
    expect(INJECT_KIND_OPENS_TURN.subagent_health).toBe(true)
    expect(injectOpensTurn({ role: 'inject', meta: { injectKind: 'subagent_health' } })).toBe(true)
  })

  it('is left alone when the row carries no kind', () => {
    expect(resolveInjectCard({ content: NOTICE, meta: {} })).toBeNull()
  })
})
