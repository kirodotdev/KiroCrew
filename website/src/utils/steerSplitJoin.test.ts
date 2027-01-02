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

  it('keeps the closing row drawn, with its controls, when it only finished the widget', () => {
    const last = { ...a(TAIL), meta: { turn_stats: { tokens: 1 }, file_changes: [{ path: 'a' }] } } as ChatMessage
    const out = joinSteerSplitConstructs([a(HEAD), steer(), last])
    expect(out).toHaveLength(3)
    expect(out[0].content).toBe(HEAD + TAIL)
    expect(isJoinedAway(out[2])).toBe(false)
    expect(out[2].content).toBe('')
    expect(out[2].meta).toBe(last.meta)
  })

  it('joins a code fence split by a steer', () => {
    const head = 'Run:\n```bash\npip install x\n'
    expect(drawn([a(head), steer(), a('pip install y\n```\nDone.')])).toEqual([
      'assistant:' + head + 'pip install y\n```\n',
      'steer',
      'assistant:Done.',
    ])
  })

  it('hides a middle row while the construct stays open across two steers', () => {
    expect(drawn([a(HEAD), steer(), a('<div>row 2</div>\n'), steer('second'), a('</mcwidget>\nAfter.')])).toEqual([
      'assistant:' + HEAD + '<div>row 2</div>\n</mcwidget>',
      'steer',
      'steer',
      'assistant:\nAfter.',
    ])
  })

  it('joins an automation steer too', () => {
    const nudge = { role: 'nudge', content: 'note', cls: '' } as ChatMessage
    expect(drawn([a(HEAD), nudge, a(TAIL)])[0]).toBe('assistant:' + HEAD + TAIL)
  })

  it.each([
    ['a streaming continuation, whose link decisions are not in yet', { ...a(TAIL, 'streaming') }],
    ['a continuation with blocked links', { ...a(TAIL), meta: { link_blocks: [{ url: 'x' }] } }],
    ['a continuation with credential placeholders', { ...a(TAIL), meta: { redactions: [{ id: 1 }] } }],
  ])('leaves %s where it is', (_name, last) => {
    const rows = [a(HEAD), steer(), last as ChatMessage]
    expect(joinSteerSplitConstructs(rows)).toBe(rows)
  })

  it('needs a steer between the rows', () => {
    const plain = [a(HEAD), a(TAIL)]
    expect(joinSteerSplitConstructs(plain)).toBe(plain)
    const rows = [a(HEAD), steer(), a('<div>row 2</div>\n'), a(TAIL)]
    expect(joinSteerSplitConstructs(rows)[3]).toBe(rows[3])
    // A compaction notice is never a continuation, even after a steer.
    const notice = { role: 'assistant', content: TAIL, cls: '', kind: 'compaction' } as unknown as ChatMessage
    const noticed = [a(HEAD), steer(), notice]
    expect(joinSteerSplitConstructs(noticed)).toBe(noticed)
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
      'assistant:',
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

  it('draws the reply whole once the continuation settles', () => {
    let state = { ...reducer(undefined, { type: '@@INIT' }), activeSlot: 'A' }
    state = reducer(state, sseChatMessage({ slot: 'A', role: 'chunk', content: HEAD, seq: 1 } as never))
    state = reducer(state, appendMessage({ role: 'user', content: 'steer', cls: 'msg msg-u', ts: 't1', meta: { steer: true, optimistic: true } }))
    state = reducer(state, sseChatMessage({ slot: 'A', role: 'chunk', content: TAIL + '\nAfter.', seq: 2 } as never))
    expect(state.messages.map(m => m.role)).toEqual(['assistant', 'user', 'streaming'])
    // Live, the halves stay as main draws them until the continuation settles.
    expect(drawn(state.messages)).toEqual(['assistant:' + HEAD, 'steer', 'streaming:' + TAIL + '\nAfter.'])
    state = reducer(state, sseChatMessage({ slot: 'A', role: '_segment' } as never))
    expect(drawn(state.messages)).toEqual(['assistant:' + HEAD + TAIL, 'steer', 'assistant:\nAfter.'])
  })

  it('is applied by the chat grouping', () => {
    const { turns } = groupDisplayItems([steer('ask'), a(HEAD), steer(), a(TAIL)])
    const contents = JSON.stringify(turns)
    expect(contents).toContain(JSON.stringify(HEAD + TAIL).slice(1, -1))
    expect(contents).not.toContain(JSON.stringify(HEAD).slice(1, -1) + '"')
  })
})
