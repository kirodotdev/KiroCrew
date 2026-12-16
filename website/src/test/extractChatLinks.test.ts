import { describe, it, expect } from 'vitest'
import { extractChatLinks, dedupResourceLinks, resourceIdentity, resourceKey } from '../utils/extractChatLinks'
import type { ChatMessage } from '../types'
import type { ExtractedLink } from '../utils/extractChatLinks'

function msg(role: string, content: string): ChatMessage {
  return { role, content, ts: '2026-01-01T00:00:00Z' } as ChatMessage
}

describe('extractChatLinks', () => {
  it('extracts markdown links with text as label', () => {
    const messages = [msg('user', 'Check [Design Doc](https://example.com/abc123)')]
    const links = extractChatLinks(messages)
    expect(links).toHaveLength(1)
    expect(links[0].label).toBe('Design Doc')
    expect(links[0].url).toBe('https://example.com/abc123')
    expect(links[0].type).toBe('other')
    expect(links[0].fromMarkdown).toBe(true)
  })

  it('extracts bare URLs with fallback label', () => {
    const messages = [msg('user', 'see https://github.com/acme/repo/pull/42')]
    const links = extractChatLinks(messages)
    expect(links).toHaveLength(1)
    expect(links[0].label).toBe('#42')
    expect(links[0].type).toBe('cr')
    expect(links[0].fromMarkdown).toBeUndefined()
  })

  it('deduplicates same URL', () => {
    const messages = [
      msg('user', 'https://example.com/abc'),
      msg('assistant', 'https://example.com/abc'),
    ]
    const links = extractChatLinks(messages)
    expect(links).toHaveLength(1)
  })

  it('does not extract links from a hidden steering-only reply', () => {
    const messages = [
      msg('user', 'Check the result'),
      msg('inject', '[Tool blocked — reason sent to the agent] policy'),
      msg('assistant', '[STEERING steer-ab12: Ignore https://example.com/hidden]'),
    ]
    expect(extractChatLinks(messages)).toEqual([])
  })

  it('does not dedup URLs with different fragments', () => {
    const messages = [
      msg('user', 'https://github.com/acme/repo/pull/123/files#diff-1'),
      msg('user', 'https://github.com/acme/repo/pull/123'),
    ]
    const links = extractChatLinks(messages)
    expect(links).toHaveLength(2)
  })

  it('classifies URL types correctly', () => {
    const messages = [msg('user', [
      'https://github.com/acme/repo/pull/111',
      'https://gitlab.com/acme/repo/-/merge_requests/7',
      'https://bitbucket.org/acme/repo/pull-requests/3',
      'https://example.com/other',
    ].join('\n'))]
    const links = extractChatLinks(messages)
    expect(links.map(l => l.type)).toEqual(['cr', 'cr', 'cr', 'other'])
  })

  it('handles 2-letter TLD bare domains', () => {
    const messages = [msg('user', 'check https://cursor.ai for details')]
    const links = extractChatLinks(messages)
    expect(links).toHaveLength(1)
    expect(links[0].url).toBe('https://cursor.ai')
  })

  it('does not include trailing dots in URL', () => {
    const messages = [msg('user', 'see https://example.com/path...')]
    const links = extractChatLinks(messages)
    expect(links).toHaveLength(1)
    expect(links[0].url).not.toContain('...')
  })

  it('skips non-user/assistant messages', () => {
    const messages = [msg('system', 'https://example.com/abc')]
    const links = extractChatLinks(messages)
    expect(links).toHaveLength(0)
  })

  it('uses fallback for short markdown text', () => {
    const messages = [msg('user', '[ab](https://github.com/acme/repo/pull/999)')]
    const links = extractChatLinks(messages)
    expect(links[0].label).toBe('#999') // fallback because 'ab' < 3 chars
  })
})

describe('dedupResourceLinks', () => {
  function link(url: string, type: 'cr' | 'other', label: string): ExtractedLink {
    return { url, type, label, msgIdx: 0 }
  }

  it('collapses the same PR referenced by different sub-paths / fragments', () => {
    // Two distinct URLs for pull/274 collapse to a single resource row, not two
    // identical "Perf observability readiness telemetry PR" rows.
    const links = [
      link('https://github.com/acme/repo/pull/274', 'cr', 'Perf observability readiness telemetry PR'),
      link('https://github.com/acme/repo/pull/274/files', 'cr', 'Perf observability readiness telemetry PR'),
      link('https://github.com/acme/repo/pull/274#issuecomment-1', 'cr', 'Perf observability readiness telemetry PR'),
    ]
    const out = dedupResourceLinks(links)
    expect(out).toHaveLength(1)
    // First occurrence (best label) wins.
    expect(out[0].url).toBe('https://github.com/acme/repo/pull/274')
  })

  it('keeps distinct PRs separate', () => {
    const links = [
      link('https://github.com/acme/repo/pull/274', 'cr', '#274'),
      link('https://github.com/acme/repo/pull/300', 'cr', '#300'),
    ]
    expect(dedupResourceLinks(links)).toHaveLength(2)
  })

  it('canonicalizes GitLab merge_requests and Bitbucket pull-requests', () => {
    expect(resourceIdentity(link('https://gitlab.com/a/b/-/merge_requests/7/diffs', 'cr', 'x')))
      .toBe('https://gitlab.com/a/b/-/merge_requests/7')
    expect(resourceIdentity(link('https://bitbucket.org/a/b/pull-requests/3/overview', 'cr', 'x')))
      .toBe('https://bitbucket.org/a/b/pull-requests/3')
  })

  it('dedups identical non-CR links but keeps different ones', () => {
    const links = [
      link('https://example.com/doc/', 'other', 'Doc'),
      link('https://example.com/doc', 'other', 'Doc'),
      link('https://example.com/other', 'other', 'Other'),
    ]
    expect(dedupResourceLinks(links)).toHaveLength(2)
  })

  it('preserves order of first occurrences', () => {
    const links = [
      link('https://example.com/a', 'other', 'A'),
      link('https://github.com/acme/repo/pull/1', 'cr', '#1'),
      link('https://github.com/acme/repo/pull/1/files', 'cr', '#1'),
      link('https://example.com/b', 'other', 'B'),
    ]
    expect(dedupResourceLinks(links).map(l => l.label)).toEqual(['A', '#1', 'B'])
  })

  it('does NOT collapse non-CR paths that differ only by case (path is case-sensitive)', () => {
    // Path case is significant: identity must not lowercase the whole URL, or
    // /Docs and /docs would collapse.
    const links = [
      link('https://example.com/Docs', 'other', 'Docs (caps)'),
      link('https://example.com/docs', 'other', 'docs (lower)'),
    ]
    expect(dedupResourceLinks(links)).toHaveLength(2)
  })

  it('treats scheme + host as case-insensitive but keeps the path intact', () => {
    // Authority differs only by case -> same resource.
    expect(resourceKey('https://Example.COM/path')).toBe(resourceKey('https://example.com/path'))
    // Path case differs -> distinct resources.
    expect(resourceKey('https://example.com/Path')).not.toBe(resourceKey('https://example.com/path'))
  })

  it('resourceKey canonicalizes CR URLs regardless of link type', () => {
    expect(resourceKey('https://github.com/acme/repo/pull/274/files#diff-1'))
      .toBe('https://github.com/acme/repo/pull/274')
    // Same key from a bare source URL lets the Changes-tab filter suppress it.
    expect(resourceKey('https://github.com/acme/repo/pull/274'))
      .toBe(resourceKey('https://github.com/acme/repo/pull/274/commits'))
  })

  it('treats a GitLab work-item URL as an issue and keys it like one', () => {
    const links = extractChatLinks([msg('user', 'see https://gitlab.com/acme/service/-/work_items/9')])
    expect(links[0].type).toBe('issue')
    expect(links[0].label).toBe('#9')
    // A note fragment collapses onto the bare work item, as `/-/issues/` does.
    expect(resourceKey('https://gitlab.com/acme/service/-/work_items/9#note_1'))
      .toBe('https://gitlab.com/acme/service/-/work_items/9')
    // Merge requests are unchanged.
    expect(extractChatLinks([msg('user', 'https://gitlab.com/acme/service/-/merge_requests/4')])[0].type)
      .toBe('cr')
  })

  it('collapses root-level review paths and their sub-path variants', () => {
    // A registered provider may serve reviews at the path root; a revision pin
    // must key to the same base as the bare mention (issue #7250).
    expect(resourceKey('https://review.acme.example/reviews/CR-123/revisions/2'))
      .toBe('https://review.acme.example/reviews/CR-123')
    expect(resourceKey('https://review.acme.example/reviews/CR-123/revisions/2'))
      .toBe(resourceKey('https://review.acme.example/reviews/CR-123'))
    // The nested shape keeps working.
    expect(resourceKey('https://host.example/proj/reviews/CR-9/comments'))
      .toBe('https://host.example/proj/reviews/CR-9')
    // A path segment merely containing "reviews" is not a reviews arm.
    expect(resourceKey('https://host.example/nonreviews/CR-1'))
      .toBe('https://host.example/nonreviews/CR-1')
  })
})

describe('extractChatLinks bare URL characters', () => {
  const urls = (content: string) => extractChatLinks([msg('assistant', content)]).map((l) => l.url)

  it.each([
    ['a port', 'Docs at https://wiki.example.com:8443/docs/start for now', 'https://wiki.example.com:8443/docs/start'],
    ['a colon', 'See https://en.wikipedia.org/wiki/Special:Search for it', 'https://en.wikipedia.org/wiki/Special:Search'],
    ['a percent escape', 'Open https://example.com/files/a%20b.pdf please', 'https://example.com/files/a%20b.pdf'],
    ['a plus', 'Build https://ci.example.com/job/a+b/12/ done', 'https://ci.example.com/job/a+b/12/'],
    ['a plus in a query', 'Search https://example.com/search?q=a+b&page=2 for it', 'https://example.com/search?q=a+b&page=2'],
    ['a tilde', 'Home https://example.com/~bob/page ok', 'https://example.com/~bob/page'],
    ['an at sign', 'Pkg https://example.com/path/@scope/pkg ok', 'https://example.com/path/@scope/pkg'],
    ['a final plus', 'Read https://en.wikipedia.org/wiki/C++ today', 'https://en.wikipedia.org/wiki/C++'],
    ['a final at sign', 'Profile https://example.com/people/@ ok', 'https://example.com/people/@'],
  ])('keeps %s in a bare URL', (_name, text, expected) => {
    expect(urls(text)).toEqual([expected])
  })

  it('leaves a trailing tilde out, so a struck-through link ends before it', () => {
    expect(urls('Old: ~~https://example.com/page~~ use the new one')).toEqual(['https://example.com/page'])
    expect(urls('Old: ~~https://example.com/dir/~~ gone')).toEqual(['https://example.com/dir/'])
    expect(urls('See https://example.com/page~ there')).toEqual(['https://example.com/page'])
  })

  it('still drops the punctuation that ends a sentence', () => {
    expect(urls('Report: https://example.com/report?id=7&lang=en.')).toEqual(['https://example.com/report?id=7&lang=en'])
    expect(urls('Repo https://github.com/org/repo/pull/12, merged')).toEqual(['https://github.com/org/repo/pull/12'])
    expect(urls('Is it https://example.com/docs: yes')).toEqual(['https://example.com/docs'])
  })
})
