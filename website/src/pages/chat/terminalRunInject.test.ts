import { describe, expect, it } from 'vitest'
import { injectOpensTurn, resolveInjectCard } from './RecoveryCard'

describe('the turn a finished terminal command starts', () => {
  const row = { role: 'inject', content: '[Terminal command finished] …', meta: { injectKind: 'terminal_run' } }

  it('is a folded note that says the command ended and the agent has its output', () => {
    expect(resolveInjectCard(row)).toMatchObject({
      kind: 'generic', title: 'Command finished', detail: 'output sent to the agent', body: row.content,
    })
  })

  it('never says that a job left in the background has finished', () => {
    const started = { ...row, content: '[Terminal command started in the background] …' }
    expect(resolveInjectCard(started)).toMatchObject({ title: 'Command started in the background' })
  })

  it('opens a turn of its own', () => {
    expect(injectOpensTurn(row)).toBe(true)
  })
})
