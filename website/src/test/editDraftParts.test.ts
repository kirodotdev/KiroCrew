import { describe, it, expect } from 'vitest'
import { draftHasCode, joinDraft, splitDraft, type CodePart, type DraftPart } from '../pages/chat/editDraftParts'

const codeParts = (parts: DraftPart[]) => parts.filter((p): p is CodePart => p.kind === 'code')

function edit(draft: string, index: number, code: string): string {
  const parts = splitDraft(draft)
  const target = codeParts(parts)[index]
  return joinDraft(parts.map(p => (p === target ? { ...p, code } : p)))
}

const FIXTURES: Record<string, string> = {
  'LF': 'Check this:\n```python\nx = 1\ny = 2\n```\nThanks',
  'CRLF': 'Check this:\r\n```python\r\nx = 1\r\ny = 2\r\n```\r\nThanks\r\n',
  'lone CR': 'Check this:\r```js\rlet a\r```\rThanks',
  'mixed endings': 'a\r\n```\nx\r\ny\r```\n\nb',
  'empty fence': 'before\n```\n```\nafter',
  'one blank line': 'before\n```\n\n```\nafter',
  'info string': '```js title="app.js" {1,3}\nconsole.log(1)\n```',
  'spaces after the closer': '```\nx\n```   \nend',
  'four-backtick fence': '````md\n```js\ninner\n```\n````\nend',
  'nested markdown fence': '```markdown\n# Doc\n```python\nprint(1)\n```\nmore\n```\nafter',
  'glued close': '```js\nx\n```**Summary**\nrest',
  'unclosed': 'look:\n```bash\nls -la\nrm x',
  'unclosed opener only': 'look:\n```',
  'fence in a list': '- item\n  ```js\n  x\n  ```\n- next',
  'fence in a quote': '> ```js\n> x\n> ```',
  'tilde fence': '~~~js\nx\n~~~',
  'twin blocks': '```js\nsame\n```\nand\n```js\nsame\n```',
  'adjacent blocks': '```\na\n```\n```\nb\n```',
  'trailing newlines': '```\nx\n```\n\n\n',
  'blank lines around a fence': 'Intro\r\n\r\n```js\r\nx\r\n```\r\n\r\nOutro\r\n',
  'no code': 'just text\nover two lines',
  'empty draft': '',
}

describe('splitDraft / joinDraft round trip', () => {
  it.each(Object.entries(FIXTURES))('%s joins back byte for byte', (_name, draft) => {
    expect(joinDraft(splitDraft(draft))).toBe(draft)
  })

  it('keeps fences inside lists and quotes and ~~~ fences as text', () => {
    for (const name of ['fence in a list', 'fence in a quote', 'tilde fence', 'no code']) {
      expect(codeParts(splitDraft(FIXTURES[name]))).toEqual([])
      expect(draftHasCode(FIXTURES[name])).toBe(false)
    }
  })

  it('cuts text and code parts on line boundaries', () => {
    expect(splitDraft(FIXTURES.LF).map(p => (p.kind === 'text' ? ['text', p.text] : ['code', p.code, p.lang]))).toEqual([
      ['text', 'Check this:'],
      ['code', 'x = 1\ny = 2', 'python'],
      ['text', 'Thanks'],
    ])
    // The blank lines that set prose apart from a fence stay out of the text box.
    expect(splitDraft(FIXTURES['blank lines around a fence']).flatMap(p => (p.kind === 'text' ? [p.text] : []))).toEqual(['Intro', 'Outro'])
  })

  it('gives the nested and four-backtick fences their whole body', () => {
    expect(codeParts(splitDraft(FIXTURES['nested markdown fence']))[0].code).toBe('# Doc\n```python\nprint(1)\n```\nmore')
    expect(codeParts(splitDraft(FIXTURES['four-backtick fence']))[0].code).toBe('```js\ninner\n```')
  })
})

describe('an edited code part', () => {
  it('changes only its own lines', () => {
    expect(edit(FIXTURES.LF, 0, 'x = 10\ny = 2')).toBe('Check this:\n```python\nx = 10\ny = 2\n```\nThanks')
  })

  it('writes its lines with the block line ending', () => {
    expect(edit(FIXTURES.CRLF, 0, 'x = 1\nz = 3')).toBe('Check this:\r\n```python\r\nx = 1\r\nz = 3\r\n```\r\nThanks\r\n')
    expect(edit(FIXTURES['lone CR'], 0, 'let b')).toBe('Check this:\r```js\rlet b\r```\rThanks')
  })

  it('tells an empty fence from one blank line', () => {
    expect(codeParts(splitDraft(FIXTURES['empty fence']))[0].raw).toBe('```\n```')
    expect(codeParts(splitDraft(FIXTURES['one blank line']))[0].raw).toBe('```\n\n```')
    expect(edit(FIXTURES['empty fence'], 0, 'x')).toBe('before\n```\nx\n```\nafter')
    expect(edit(FIXTURES['one blank line'], 0, 'x')).toBe('before\n```\nx\n```\nafter')
    expect(edit(FIXTURES.LF, 0, '')).toBe('Check this:\n```python\n```\nThanks')
  })

  it('keeps the info string, the glued prose and an unclosed fence open', () => {
    expect(edit(FIXTURES['info string'], 0, 'go()')).toBe('```js title="app.js" {1,3}\ngo()\n```')
    expect(splitDraft(FIXTURES['glued close']).map(p => p.kind)).toEqual(['code', 'text'])
    expect(edit(FIXTURES['glued close'], 0, 'y')).toBe('```js\ny\n```**Summary**\nrest')
    expect(edit(FIXTURES.unclosed, 0, 'pwd')).toBe('look:\n```bash\npwd')
    expect(edit(FIXTURES['unclosed opener only'], 0, 'pwd')).toBe('look:\n```\npwd')
  })

  it('edits the second of twin blocks without touching the first', () => {
    expect(edit(FIXTURES['twin blocks'], 1, 'other')).toBe('```js\nsame\n```\nand\n```js\nother\n```')
  })
})
