import { describe, expect, it } from 'vitest'
import { contrast } from './cardLook'
import { allowLook, headline, leadOf, onStrip, ownLook, stripLook } from './commandLook'

describe('how a command card is painted', () => {
  it('reads in both of its own colour sets', () => {
    for (const l of [ownLook(true), ownLook(false)]) for (const c of [l.ink, l.muted, l.accent]) expect(contrast(c, l.surface)).toBeGreaterThanOrEqual(4.5)
  })
  it('reads on the command\'s ground under any accent', () => {
    for (const accent of ['#000000', '#157a45', '#7a1111', '#ef9a85', '#ffffff']) {
      const v = stripLook(accent) as Record<string, string>
      expect(v['--card']).toBe('#08090b')
      expect(contrast(v['--command'], '#08090b')).toBeGreaterThanOrEqual(7)
      for (const c of [onStrip(accent), v['--command-lead']]) expect(contrast(c, '#08090b')).toBeGreaterThanOrEqual(5.5)
      expect(contrast(v['--accent-fg'], v['--accent'])).toBeGreaterThanOrEqual(4.5)
      expect(contrast(v['--muted'], '#08090b')).toBeGreaterThanOrEqual(4.5)
    }
  })
})

it('draws Allow once in one of the dashboard\'s two greens, the one that stands out on its ground', () => {
  for (const ground of ['#08090b', '#ffffff', '#231d1f', '#157a45', '#7ee2a2']) {
    const v = allowLook(ground) as Record<string, string>
    expect([ownLook(true).accent, ownLook(false).accent]).toContain(v['--accent'])
    expect(contrast(v['--accent'], ground)).toBeGreaterThanOrEqual(3)
    expect(contrast(v['--accent-fg'], v['--accent'])).toBeGreaterThanOrEqual(4.5)
  }
})

describe('the title out of the Bot\'s words', () => {
  it.each([
    ['把 2.4.0 发到测试站，发完把地址给你。', '把 2.4.0 发到测试站', '发完把地址给你。'],
    ['登录线上只读账号。会打开浏览器，让你确认。', '登录线上只读账号', '会打开浏览器，让你确认。'],
    ['Ship v2.4.0 to staging. I send the link after.', 'Ship v2.4.0 to staging', 'I send the link after.'],
    ['删旧日志，腾出空间', '删旧日志，腾出空间', ''],
  ])('%s', (said, title, rest) => expect(headline(said)).toEqual({ title, rest }))
  it('takes none that is too long or empty', () => {
    expect(headline('word '.repeat(40))).toBeNull()
    expect(headline('  ')).toBeNull()
  })
  it('shows a hidden character in it', () => expect(headline('List\u202e it')?.title).toContain('[U+202E]'))
})

describe('the part of a command drawn heavier', () => {
  it.each([
    ['npm run deploy -- --stage test', 'npm run deploy'], ['aws sso login --profile x', 'aws sso login'], ['rm -rf /srv/x', 'rm'],
    ['ls; rm -rf /', ''], ['ls && x', ''], ['ls\nrm x', ''], ['echo $(id)', ''],
  ])('%s', (command, lead) => expect(leadOf(command)).toBe(lead))
})
