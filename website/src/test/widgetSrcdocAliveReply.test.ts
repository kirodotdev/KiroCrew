/** Executes the REAL alive reply, extracted from buildSrcdoc's own output, and
 * pins its contract: it answers a ping from its parent, and nothing else. */
import { describe, it, expect, beforeAll, beforeEach, onTestFinished, vi } from 'vitest'
import { buildSrcdoc, FRAME_ALIVE_MESSAGE_TYPE, FRAME_PING_MESSAGE_TYPE } from '../lib/widgetSrcdoc'

function replyScript(out: string): string | undefined {
  const doc = new DOMParser().parseFromString(out, 'text/html')
  return Array.from(doc.querySelectorAll('script'))
    .map((s) => s.textContent ?? '')
    .find((t) => t.includes(FRAME_PING_MESSAGE_TYPE))
}

const posted: unknown[] = []
const parentStub = { postMessage: (msg: unknown) => posted.push(msg) }
const measuringParent = { ...parentStub }

function send(source: unknown, data: unknown) {
  const ev = new MessageEvent('message', { data })
  Object.defineProperty(ev, 'source', { value: source })
  window.dispatchEvent(ev)
}

describe('frame alive reply', () => {
  beforeAll(() => {
    for (const [aliveReply, parent] of [[true, parentStub], ['height', measuringParent]] as const) {
      const script = replyScript(buildSrcdoc({ html: '<p>probe</p>', themeVars: {}, mode: 'dark', aliveReply }))
      if (!script) throw new Error('alive reply not found in srcdoc')
      new Function('parent', script)(parent)
    }
  })
  beforeEach(() => {
    posted.length = 0
  })

  it('answers a ping from its parent', () => {
    send(parentStub, { type: FRAME_PING_MESSAGE_TYPE })
    expect(posted).toEqual([{ type: FRAME_ALIVE_MESSAGE_TYPE }])
  })

  it('ignores a ping from any other window, and any other message', () => {
    send({}, { type: FRAME_PING_MESSAGE_TYPE })
    send(parentStub, { type: 'something-else' })
    send(parentStub, null)
    expect(posted).toEqual([])
  })

  it('says how tall the page is too, for a host that asked for it', () => {
    vi.spyOn(document.body, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 4, 300, 70.4))
    // As the height reporter measures it: a margin the page gives its body counts.
    document.body.style.marginBottom = '16px'
    onTestFinished(() => { vi.restoreAllMocks(); document.body.style.marginBottom = '' })
    send(measuringParent, { type: FRAME_PING_MESSAGE_TYPE })
    expect(posted).toEqual([{ type: FRAME_ALIVE_MESSAGE_TYPE, height: 91 }])
  })

  it('is absent unless asked for', () => {
    expect(replyScript(buildSrcdoc({ html: '<p>probe</p>', themeVars: {}, mode: 'dark' }))).toBeUndefined()
  })
})
