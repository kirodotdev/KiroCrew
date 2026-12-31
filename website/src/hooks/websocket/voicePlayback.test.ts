import { afterEach, describe, expect, it } from 'vitest'
import type { ChatMessage } from '../../types'
import { replyOfLastTurn, turnWasDictated } from './voicePlayback'
import { _resetDictationProvenance, noteDictatedSend } from '../../chat-core/composer/dictationProvenance'

describe('replyOfLastTurn', () => {
  it('selects the visible reply before a hidden steering-only row', () => {
    const visible = { role: 'assistant', content: 'The visible result is ready.' } as ChatMessage
    const messages = [
      { role: 'user', content: 'Check the result' },
      visible,
      { role: 'inject', content: '[Tool blocked — reason sent to the agent] policy' },
      { role: 'assistant', content: '[STEERING steer-ab12: Recorded the blocked command.]' },
    ] as ChatMessage[]

    expect(replyOfLastTurn(messages)).toBe(visible)
  })
})

describe('turnWasDictated', () => {
  afterEach(() => _resetDictationProvenance())

  const user = (meta: Record<string, unknown>) => ({ role: 'user', content: 'q', meta }) as ChatMessage
  const row = (role: string, meta?: Record<string, unknown>) => ({ role, content: 'x', meta }) as ChatMessage
  const streaming = row('streaming')

  it.each([
    ['a typed opener', [user({ sendId: 'typed' }), streaming], false],
    ['a dictated opener', [user({ sendId: 'spoken' }), streaming], true],
    ['an earlier turn that was dictated', [user({ sendId: 'spoken' }), row('assistant'), user({ sendId: 'typed' }), streaming], false],
    ['a dictated steer into a typed turn', [user({ sendId: 'typed' }), row('assistant'), user({ sendId: 'spoken', steer: true }), streaming], true],
    ['a merged queue row whose first send was dictated', [user({ sendId: 'typed', sendIds: ['spoken', 'typed'] }), streaming], true],
    ['a steered nudge inside a dictated turn', [user({ sendId: 'spoken' }), row('assistant'), row('nudge', { steer: true }), streaming], true],
    ['a typed crewmate send waiting behind a dictated turn', [user({ sendId: 'spoken' }), row('assistant'), row('queued', { responsiveSend: true, sendId: 'typed' }), streaming], true],
    ['a dictated crewmate send that opened its own turn after a typed turn', [user({ sendId: 'typed' }), row('assistant'), user({ responsiveSend: true, sendId: 'spoken' }), streaming], true],
    ['a dictated crewmate send steered into a typed turn', [user({ sendId: 'typed' }), row('assistant'), user({ responsiveSend: true, steer: true, sendId: 'spoken' }), streaming], true],
    ['a typed crewmate send that opened its own turn after a dictated turn', [user({ sendId: 'spoken' }), row('assistant'), user({ responsiveSend: true, sendId: 'typed' }), streaming], false],
    ['a typed send parked in a running dictated turn', [user({ sendId: 'spoken' }), row('assistant'), user({ queuedEntryId: 'q1', sendId: 'typed' }), row('assistant'), streaming], false],
    ['a dictated send parked behind a typed turn, in its own turn', [user({ sendId: 'typed' }), row('assistant'), user({ queuedEntryId: 'q1', sendId: 'spoken' }), row('assistant'), streaming], true],
  ])('%s', (_name, messages, expected) => {
    noteDictatedSend('spoken')
    expect(turnWasDictated(messages as ChatMessage[])).toBe(expected)
  })
})
