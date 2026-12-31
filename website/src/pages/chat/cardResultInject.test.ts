import { describe, expect, it } from 'vitest'
import { injectOpensTurn, resolveInjectCard } from './RecoveryCard'

describe('the turn a change card the chat asked for starts once it is answered, or once its restart ran or did not', () => {
  const row = { role: 'inject', content: '[Change card result] …', meta: { injectKind: 'card_result' } }

  it('is a folded note titled for the card it answers, never the person’s bubble', () => {
    expect(resolveInjectCard(row)).toMatchObject({
      kind: 'generic', title: 'Card answered', detail: 'result sent to the agent', body: row.content,
    })
  })

  it('opens a turn of its own', () => {
    expect(injectOpensTurn(row)).toBe(true)
  })
})
