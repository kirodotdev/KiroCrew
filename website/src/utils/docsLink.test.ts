import { describe, expect, it } from 'vitest'
import { docSectionHref, tipLinkHref } from './docsLink'

const BASE = 'https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs'

describe('docSectionHref', () => {
  it('resolves a file and heading anchor', () => {
    expect(docSectionHref('connections.md#atlassian-organization-admin-checklist')).toBe(
      `${BASE}/connections.md#atlassian-organization-admin-checklist`,
    )
  })

  it.each([
    undefined,
    '',
    'connections.md',
    'https://evil.example/x.md#a',
    '//evil.example/x.md#a',
    '../secrets.md#a',
    'guides/x.md#a',
    'x.md?ref=y#a',
    'X.md#a',
    'x_y.md#a',
    'x.md#',
    'x.md#a#b',
    'x.md#a/b',
    'x.md#a b',
    'x.md#-a',
    'x.md#a--b',
    'x.md#"><script>',
    '#anchor',
    'javascript:alert(1)',
  ])('refuses %s', section => {
    expect(docSectionHref(section)).toBeNull()
  })
})

describe('tipLinkHref', () => {
  it.each([
    ['https://example.com/guide', 'https://example.com/guide'],
    ['https://example.com/guide/a/b', 'https://example.com/guide/a/b'],
    ['http://example.com/a?b=c#d', 'http://example.com/a?b=c#d'],
    ['skills.md', `${BASE}/skills.md`],
  ])('resolves %s', (link, href) => {
    expect(tipLinkHref(link)).toBe(href)
  })

  it.each([
    undefined,
    '',
    'javascript:alert(1)',
    'JavaScript:alert(1)',
    'data:text/html,<b>x</b>',
    'vbscript:x',
    'ftp://example.com/x.md',
    'file:///etc/passwd',
    '//evil.example/x.md',
    '/files',
    '../secrets.md',
    'https://user:pw@evil.example/x',
    'https://user@evil.example/x',
    'https://',
  ])('refuses %s', link => {
    expect(tipLinkHref(link)).toBeNull()
  })
})
