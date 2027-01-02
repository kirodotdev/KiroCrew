/**
 * The ignored-manifest-key warning cites the App Kit manifest reference. That one
 * address is a link; any other address in the same text stays plain text, so server
 * text still cannot offer the reader a link to anywhere else.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { withOriginLink } from '../components/withOriginLink'
import ErrorNotice from '../components/ErrorNotice'

const REFERENCE = 'https://github.com/kirodotdev/KiroCrew/blob/main/docs/app-kit/manifest-reference.md#permissions'
const WARNING = `ignored unknown manifest keys, which grant nothing (the known keys: ${REFERENCE}): 'permissions.terminal'`

describe('withOriginLink manifest reference', () => {
  it('links the whole reference address as its own text and keeps the sentence around it', () => {
    const { container } = render(<div>{withOriginLink(WARNING)}</div>)
    const links = screen.getAllByRole('link')
    expect(links).toHaveLength(1)
    expect(links[0]).toHaveAccessibleName(REFERENCE)
    expect(links[0]).toHaveAttribute('href', REFERENCE)
    expect(links[0]).toHaveAttribute('target', '_blank')
    expect(links[0].getAttribute('rel')).toContain('noopener')
    expect(container.textContent).toBe(WARNING)
  })

  it('links the address without an anchor', () => {
    const bare = REFERENCE.split('#')[0]
    render(<div>{withOriginLink(`see ${bare}.`)}</div>)
    expect(screen.getByRole('link', { name: bare })).toHaveAttribute('href', bare)
  })

  it('a notice given max-w-none! fills its banner instead of the reading-width cap', () => {
    render(<ErrorNotice message={WARNING} messageClassName="max-w-none!" />)
    const message = screen.getByRole('link').parentElement as HTMLElement
    expect(message).toHaveClass('max-w-none!')
  })

  it.each([
    ['a GitHub line fragment', `${REFERENCE.split('#')[0]}#L12`],
    ['an uppercase fragment', `${REFERENCE.split('#')[0]}#Permissions`],
    ['another repository', 'https://github.com/evil/KiroCrew/blob/main/docs/app-kit/manifest-reference.md#permissions'],
    ['another file', 'https://github.com/kirodotdev/KiroCrew/blob/main/README.md'],
    ['a longer file name', 'https://github.com/kirodotdev/KiroCrew/blob/main/docs/app-kit/manifest-reference.md-old'],
    ['another host', 'https://example.com/docs/app-kit/manifest-reference.md'],
    ['a plain http address', 'http://github.com/kirodotdev/KiroCrew/blob/main/docs/app-kit/manifest-reference.md'],
  ])('leaves %s as text', (_name, address) => {
    const message = `the known keys: ${address}`
    const { container } = render(<div>{withOriginLink(message)}</div>)
    expect(screen.queryByRole('link')).toBeNull()
    expect(container.textContent).toBe(message)
  })

  it('returns a message with no address unchanged', () => {
    render(<div>{withOriginLink('Failed to save')}</div>)
    expect(screen.queryByRole('link')).toBeNull()
    expect(screen.getByText('Failed to save')).toBeInTheDocument()
  })
})
