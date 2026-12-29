import { describe, expect, it } from 'vitest'
import type { ChatMessage } from '../types'
import { isJoinedAway, joinSteerSplitConstructs } from './steerSplitJoin'
import { groupDisplayItems } from '../pages/chat/groupDisplayItems'
import reducer, { appendMessage, sseChatMessage } from '../store/chatSlice'

const a = (content: string, role: ChatMessage['role'] = 'assistant'): ChatMessage => ({ role, content, cls: '' } as ChatMessage)
const steer = (content = 'steer'): ChatMessage => ({ role: 'user', content, cls: 'msg msg-u', meta: { steer: true } } as ChatMessage)

const HEAD = 'Here:\n<mcwidget title="t">\n<div>row 1</div>\n'
const TAIL = '<div>row 2</div>\n</mcwidget>'

const drawn = (msgs: ChatMessage[]) =>
  joinSteerSplitConstructs(msgs).filter(m => !isJoinedAway(m)).map(m => (m.role === 'user' ? 'steer' : `${m.role}:${m.content}`))

describe('joinSteerSplitConstructs', () => {
  it('draws a widget a steer split whole above the steer', () => {
    expect(drawn([a(HEAD), steer(), a(TAIL + '\nAfter the widget.')])).toEqual([
      'assistant:' + HEAD + TAIL,
      'steer',
      'assistant:\nAfter the widget.',
    ])
  })

  it('hides a continuation that only finished the widget, keeping row indices', () => {
    const rows = [a(HEAD), steer(), a(TAIL)]
    const out = joinSteerSplitConstructs(rows)
    expect(out).toHaveLength(3)
    expect(out[0].content).toBe(HEAD + TAIL)
    expect(isJoinedAway(out[2])).toBe(true)
    expect(drawn(rows)).toEqual(['assistant:' + HEAD + TAIL, 'steer'])
  })

  it('joins a code fence and a live streaming continuation', () => {
    const head = 'Run:\n```bash\npip install x\n'
    expect(drawn([a(head), steer(), a('pip install y\n```\nDone.', 'streaming')])).toEqual([
      'assistant:' + head + 'pip install y\n```\n',
      'steer',
      'streaming:Done.',
    ])
  })

  it('keeps joining while the construct is still open', () => {
    expect(drawn([a(HEAD), steer(), a('<div>row 2</div>\n', 'streaming')])).toEqual([
      'assistant:' + HEAD + '<div>row 2</div>\n',
      'steer',
    ])
  })

  it('joins an options marker split by a steer', () => {
    expect(drawn([a('Pick one.\n[OPTIONS: Merge it | Skip'), steer(), a(' it]\nAnd more.')])).toEqual([
      'assistant:Pick one.\n[OPTIONS: Merge it | Skip it]\n',
      'steer',
      'assistant:And more.',
    ])
  })

  it('leaves a finished options marker alone', () => {
    const rows = [a('Pick one:\n[OPTIONS: A | B]'), steer(), a('Sure, doing A.')]
    expect(joinSteerSplitConstructs(rows)).toBe(rows)
  })

  it.each([
    ['in inline code', 'End with `[OPTIONS: A | B]` on its own line.'],
    ['in prose', 'Explain the literal [OPTIONS:] syntax here'],
    ['with no closer that the next row finishes', 'Type [OPTIONS: to start a marker'],
  ])('leaves a marker named %s alone', (_name, head) => {
    const rows = [a(head), steer(), a('Sure, doing A.')]
    expect(joinSteerSplitConstructs(rows)).toBe(rows)
  })

  it('stops at the part that closes the construct at its very end', () => {
    expect(drawn([a(HEAD), steer(), a(TAIL), steer('second'), a('Plain reply.')])).toEqual([
      'assistant:' + HEAD + TAIL,
      'steer',
      'steer',
      'assistant:Plain reply.',
    ])
  })

  it('leaves rows alone when nothing is split, or a tool row stands between', () => {
    const plain = [a('Done.'), steer(), a('Next.')]
    expect(joinSteerSplitConstructs(plain)).toBe(plain)
    const tool = [a(HEAD), { role: 'tool', content: 'x', cls: '' } as ChatMessage, a(TAIL)]
    expect(joinSteerSplitConstructs(tool)).toBe(tool)
  })

  it('hands back the same joined objects while the rows are unchanged', () => {
    const rows = [a(HEAD), steer(), a(TAIL + '\nAfter.')]
    const one = joinSteerSplitConstructs(rows)
    const two = joinSteerSplitConstructs([...rows])
    expect(two[0]).toBe(one[0])
    expect(two[2]).toBe(one[2])
  })

  it('draws the live stream whole when a steer lands inside a widget', () => {
    let state = { ...reducer(undefined, { type: '@@INIT' }), activeSlot: 'A' }
    state = reducer(state, sseChatMessage({ slot: 'A', role: 'chunk', content: HEAD, seq: 1 } as never))
    state = reducer(state, appendMessage({ role: 'user', content: 'steer', cls: 'msg msg-u', ts: 't1', meta: { steer: true, optimistic: true } }))
    state = reducer(state, sseChatMessage({ slot: 'A', role: 'chunk', content: TAIL + '\nAfter.', seq: 2 } as never))
    expect(state.messages.map(m => m.role)).toEqual(['assistant', 'user', 'streaming'])
    expect(drawn(state.messages)).toEqual(['assistant:' + HEAD + TAIL, 'steer', 'streaming:\nAfter.'])
  })

  it('is applied by the chat grouping', () => {
    const { turns } = groupDisplayItems([steer('ask'), a(HEAD), steer(), a(TAIL)])
    const contents = JSON.stringify(turns)
    expect(contents).toContain(JSON.stringify(HEAD + TAIL).slice(1, -1))
    expect(contents).not.toContain('"content":""')
  })
})
