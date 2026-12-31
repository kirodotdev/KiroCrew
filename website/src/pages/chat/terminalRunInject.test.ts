import { describe, expect, it } from 'vitest'
import { injectOpensTurn, resolveInjectCard } from './RecoveryCard'

describe('the turn a finished terminal command starts', () => {
  const row = { role: 'inject', content: '[Terminal command finished] …', meta: { injectKind: 'terminal_run' } }

  it('is a folded note that says the command ended and the agent has its output', () => {
    expect(resolveInjectCard(row)).toMatchObject({
      kind: 'generic', title: 'Command finished', detail: 'output sent to the agent', body: row.content,
    })
  })

  it('opens a turn of its own', () => {
    expect(injectOpensTurn(row)).toBe(true)
  })
})
