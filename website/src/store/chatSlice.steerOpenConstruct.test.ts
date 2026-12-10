/**
 * Finalize-on-steer follows the gateway's cut.
 *
 * The gateway cuts the reply's segment when it handles a steer, and holds the
 * cut while the reply ends inside an open `<mcwidget>`, code fence or options
 * marker. Its `steer_push` echo carries `held` in that case. So an optimistic
 * steer bubble freezes nothing; the echo freezes the streaming message above
 * it, unless the cut is held, and then the `chat_segment` that pays the cut
 * does. The browser never judges the construct itself, so a fence form only
 * the gateway recognises (`~~~`, an indented fence) cannot split the reply.
 */
import { describe, it, expect } from 'vitest'
import reducer, { appendMessage, appendSlotMessage, sseChatMessage } from './chatSlice'
import type { ChatMessage } from '../types'

const SLOT = 'slot-a'
const WIDGET_HEAD = 'Here:\n<mcwidget title="t">\n<div>row 1</div>\n'
const WIDGET_TAIL = '<div>row 2</div>\n</mcwidget>\n'

let seq = 0
const chunk = (content: string) => sseChatMessage({ slot: SLOT, role: 'chunk', content, seq: ++seq } as never)
const segment = () => sseChatMessage({ slot: SLOT, role: '_segment' } as never)

function streaming(text: string) {
  seq = 0
  let state = reducer(undefined, { type: '@@INIT' })
  state = { ...state, activeSlot: SLOT }
  return reducer(state, chunk(text))
}

const steer = (sendId: string) => appendMessage({
  role: 'user', content: 'steer message', cls: 'msg msg-u',
  ts: '2026-01-01T00:00:00.000Z',
  meta: { steer: true, optimistic: true, sendId },
})

const echo = (sendId: string, held = false) => appendSlotMessage({
  slot: SLOT,
  held,
  message: { role: 'user', content: 'steer message', cls: 'msg msg-u', meta: { steer: true, sendId } },
})

const shape = (msgs: ChatMessage[]) =>
  msgs.map(m => (m.role === 'user' ? 'steer' : `${m.role}:${m.content}`))

describe('finalize-on-steer follows the gateway cut', () => {
  it('keeps the reply live above an optimistic bubble until the echo', () => {
    let state = streaming('Before the steer.')
    state = reducer(state, steer('s1'))
    state = reducer(state, chunk(' Still before the gateway cut.'))
    expect(shape(state.messages)).toEqual(['streaming:Before the steer. Still before the gateway cut.', 'steer'])

    state = reducer(state, echo('s1'))
    state = reducer(state, chunk('After the steer.'))
    expect(shape(state.messages)).toEqual([
      'assistant:Before the steer. Still before the gateway cut.',
      'steer',
      'streaming:After the steer.',
    ])
  })

  it('keeps a held widget streaming above the bubble until the gateway pays the cut', () => {
    let state = streaming(WIDGET_HEAD)
    state = reducer(state, steer('s1'))
    state = reducer(state, echo('s1', true))
    state = reducer(state, chunk(WIDGET_TAIL))
    expect(shape(state.messages)).toEqual(['streaming:' + WIDGET_HEAD + WIDGET_TAIL, 'steer'])

    state = reducer(state, segment())
    state = reducer(state, chunk('After the widget.'))
    expect(shape(state.messages)).toEqual([
      'assistant:' + WIDGET_HEAD + WIDGET_TAIL,
      'steer',
      'streaming:After the widget.',
    ])
  })

  it.each([
    ['a tilde fence', 'here:\n~~~python\nprint(1)\n', 'print(2)\n~~~\n'],
    ['a fence indented in a list item', '1. Run:\n   ```bash\n   pip install x\n', '   ```\n'],
  ])('keeps %s whole when the gateway holds the cut', (_name, head, tail) => {
    let state = streaming(head)
    state = reducer(state, steer('s1'))
    state = reducer(state, echo('s1', true))
    state = reducer(state, chunk(tail))
    state = reducer(state, segment())
    expect(shape(state.messages)).toEqual(['assistant:' + head + tail, 'steer'])
  })

  it('freezes text that looks open when the gateway cut it', () => {
    let state = streaming('Answer\n[OPTIONS: A | B]')
    state = reducer(state, steer('s1'))
    state = reducer(state, echo('s1'))
    state = reducer(state, chunk('After the steer.'))
    expect(shape(state.messages)).toEqual([
      'assistant:Answer\n[OPTIONS: A | B]',
      'steer',
      'streaming:After the steer.',
    ])
  })

  it('freezes at a steer echoed from another tab unless the cut is held', () => {
    let state = streaming('Before the steer.')
    state = reducer(state, echo('other'))
    state = reducer(state, chunk('After the steer.'))
    expect(shape(state.messages)).toEqual(['assistant:Before the steer.', 'steer', 'streaming:After the steer.'])

    state = streaming(WIDGET_HEAD)
    state = reducer(state, echo('other', true))
    state = reducer(state, chunk(WIDGET_TAIL))
    expect(shape(state.messages)).toEqual(['streaming:' + WIDGET_HEAD + WIDGET_TAIL, 'steer'])
  })
})
