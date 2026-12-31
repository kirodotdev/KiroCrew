import { describe, it, expect } from 'vitest'
import { authoredLinkLabel } from '../components/markdown/linkTargets'

const HREF = 'https://docs.example.com/docs/abc123/plan'

describe('authoredLinkLabel', () => {
  it.each([
    ['a name', 'Launch plan', HREF, 'Launch plan'],
    ['a name with spaces around it', '  Launch plan ', HREF, 'Launch plan'],
    ['only the host of a deeper URL', 'docs.example.com', HREF, 'docs.example.com'],
    ['the URL itself', HREF, HREF, undefined],
    ['the URL without its scheme', 'docs.example.com/docs/abc123/plan', HREF, undefined],
    ['the URL with a trailing slash', `${HREF}/`, HREF, undefined],
    ['the URL without its scheme, with a port', 'docs.example.com:8443/plan', 'https://docs.example.com:8443/plan', undefined],
    ['the URL without its scheme, with the default port', 'docs.example.com:443/plan', 'https://docs.example.com/plan', undefined],
    ['an autolinked www address', 'www.example.com', 'http://www.example.com', undefined],
    ['empty text', '', HREF, undefined],
    ['no text', undefined, HREF, undefined],
  ])('%s', (_case, text, href, expected) => {
    expect(authoredLinkLabel(text, href)).toBe(expected)
  })
})
