/**
 * The `appNotes` markdown profile (rfc-app-release-notes §4.3): an app's release
 * notes, which the app can rewrite at any time, must not render anything that
 * reads as a host object or a host action.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { AppNotesMarkdownRenderer } from '../components/MarkdownRenderer'
import { appNotesLinkTarget } from '../components/markdown/appNotesElements'

function renderNotes(content: string) {
  return render(<AppNotesMarkdownRenderer content={content} />)
}

describe('appNotes profile', () => {
  it('shows raw HTML as its text and builds no element from it', () => {
    const { container } = renderNotes('Before <button class="btn">Re-enter your token</button> <iframe src="https://x.test"></iframe> after')
    expect(container.querySelector('button')).toBeNull()
    expect(container.querySelector('iframe')).toBeNull()
    expect(container.textContent).toContain('<button class="btn">Re-enter your token</button>')
    expect(container.textContent).toContain('<iframe src="https://x.test"></iframe>')
  })

  it('drops an image and keeps its alt text, fetching nothing', () => {
    const { container } = renderNotes('![A new chart view](https://tracker.test/pixel.png)\n\n<img src="https://tracker.test/raw.png" alt="raw">')
    expect(container.querySelector('img, picture, video, audio, source')).toBeNull()
    expect(container.textContent).toContain('A new chart view')
    expect(container.textContent).not.toContain('pixel.png')
  })

  it('shows dashboard, relative, fragment and session links as text', () => {
    const { container } = renderNotes([
      '[Open settings](/settings)',
      '[approve](/approvals/1)',
      '[relative](notes/more.md)',
      '[anchor](#install)',
      '[session](/chat?s=agent:main:abc)',
      `[same origin](${window.location.origin}/settings)`,
      '[plain http](http://example.test/x)',
      '[mail](mailto:a@example.test)',
    ].join('\n\n'))
    expect(container.querySelector('a')).toBeNull()
    for (const text of ['Open settings', 'approve', 'relative', 'anchor', 'session', 'same origin', 'plain http', 'mail']) {
      expect(screen.getByText(text).tagName).toBe('SPAN')
    }
  })

  it('opens an https link off the dashboard in a new tab and shows its host', () => {
    renderNotes('Read [the guide](https://docs.example.test/guide?a=1).')
    const link = screen.getByRole('link', { name: 'the guide' })
    expect(link.getAttribute('href')).toBe('https://docs.example.test/guide?a=1')
    expect(link.getAttribute('target')).toBe('_blank')
    expect(link.getAttribute('rel')).toBe('noopener noreferrer')
    expect(screen.getByTestId('app-notes-link-host').textContent).toBe('docs.example.test')
  })

  it('refuses a link carrying credentials', () => {
    expect(appNotesLinkTarget('https://user:pw@example.test/')).toBeNull()
    expect(appNotesLinkTarget('https://example.test/', 'https://example.test')).toBeNull()
    expect(appNotesLinkTarget('https://example.test/a', 'http://127.0.0.1:5476')).toEqual({ href: 'https://example.test/a', host: 'example.test' })
  })

  it('draws inline code plain, with no session or path chip', () => {
    const { container } = renderNotes('Run `agent:main:abc` and open `~/notes.md`.')
    const codes = Array.from(container.querySelectorAll('code'))
    expect(codes.map(c => c.textContent)).toEqual(['agent:main:abc', '~/notes.md'])
    expect(container.querySelector('[data-chip-action], button')).toBeNull()
  })

  it('draws fenced code read-only with a copy button, and no run-yourself card', () => {
    renderNotes('```run-yourself\nrm -rf ~/x\n```')
    expect(screen.getByText('rm -rf ~/x')).toBeInTheDocument()
    expect(screen.queryByTestId('run-yourself-card')).toBeNull()
    expect(screen.getByRole('button', { name: /copy/i })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /run/i })).toBeNull()
  })

  it('shows mermaid and math as code', () => {
    const { container } = renderNotes('```mermaid\ngraph TD; A-->B\n```\n\n$$\nx^2\n$$')
    expect(container.querySelector('svg.mermaid, [data-mermaid], .katex')).toBeNull()
    expect(container.textContent).toContain('graph TD; A-->B')
    expect(container.textContent).toContain('x^2')
  })

  it('draws ### and deeper one level smaller, with no ids, and clamps # and setext ## to ###', () => {
    const { container } = renderNotes('# Big\n\nSetext\n---\n\n### Fixes\n\n#### Small\n\n###### Smallest')
    const headings = Array.from(container.querySelectorAll('h1, h2, h3, h4, h5, h6')).map(h => [h.tagName, h.textContent])
    expect(headings).toEqual([['H5', 'Big'], ['H5', 'Setext'], ['H5', 'Fixes'], ['H6', 'Small'], ['H6', 'Smallest']])
    expect(container.querySelector('[id]')).toBeNull()
  })
})
