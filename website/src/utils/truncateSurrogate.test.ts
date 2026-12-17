import { describe, expect, it } from 'vitest'

import { truncate } from '../apps/auto-improvement/lib/agentSession'
import { shortImageLabel } from './imageComments'
import { formatRawCommand } from './toolCallTitle'
import { runYourselfSummary } from '../components/RunYourselfCard'
import { formatToken } from './pasteTokens'
import { knowledgeMeta } from '../chat-core/composer/outgoingTurn'
import { parseNativeNotifyEnvelope, NATIVE_NOTIFY_TYPE, NATIVE_NOTIFY_VERSION } from '../lib/nativeNotify'
import { readInvocationMessage, APP_FRAME_TAG } from '../appFrame/frameProtocol'
import { parseThemeCss } from '../lib/themeCssImport'
import { expandPastesCapped, PINNED_PASTE_HEAD_CHARS } from './pinnedPrompt'

const lone = /[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]/

describe('truncation never leaves a lone surrogate', () => {
  it('agentSession truncate', () => {
    expect(lone.test(truncate('a'.repeat(47) + '😀tail'))).toBe(false)
  })
  it('shortImageLabel', () => {
    expect(lone.test(shortImageLabel('a'.repeat(31) + '😀' + 'b'.repeat(20)))).toBe(false)
  })
  it('formatRawCommand', () => {
    expect(lone.test(formatRawCommand('a'.repeat(79) + '😀' + 'b'.repeat(20)))).toBe(false)
  })
  it('runYourselfSummary', () => {
    for (let n = 1; n < 400; n++) {
      const out = runYourselfSummary(`summary="${'x'.repeat(n)}😀${'y'.repeat(300)}"`)
      expect(lone.test(out ?? '')).toBe(false)
    }
  })
  it('expandPastesCapped', () => {
    const content = 'x'.repeat(PINNED_PASTE_HEAD_CHARS - 1) + '😀' + 'y'.repeat(50)
    const block = { id: 'a', seq: 1, lines: 1, content }
    const out = expandPastesCapped(formatToken(block), [block])
    expect(lone.test(out)).toBe(false)
  })
  it('knowledgeMeta', () => {
    const block = { items: [{ title: 't', content: 'x'.repeat(1999) + '😀tail' }], totalTokens: 1 }
    expect(lone.test(knowledgeMeta(block as never).content[0].text)).toBe(false)
  })
  it('parseNativeNotifyEnvelope', () => {
    const env = parseNativeNotifyEnvelope({ type: NATIVE_NOTIFY_TYPE, v: NATIVE_NOTIFY_VERSION, title: 'a'.repeat(199) + '😀', body: 'b'.repeat(999) + '😀', tag: 'c'.repeat(199) + '😀', silent: false })
    expect(lone.test(`${env?.title}${env?.body}${env?.tag}`)).toBe(false)
  })
  it('parseThemeCss name', () => {
    const out = parseThemeCss(`/* name: ${'n'.repeat(59)}😀 */ :root { --bg: #000; }`)
    expect(lone.test(out.name ?? '')).toBe(false)
  })
  it('readInvocationMessage failure text', () => {
    const m = readInvocationMessage({ [APP_FRAME_TAG]: 1, type: 'failed', message: 'x'.repeat(199) + '😀' })
    expect(lone.test(m?.type === 'failed' ? m.message : '')).toBe(false)
  })
})
