/**
 * A chat an App opened through the Crew API says so on its sidebar row: an App glyph and
 * the App's name, the full sentence in the tooltip and for screen readers.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { i18nT } from '../../i18n/t'
import { SessionAppMark, appMarkText } from './SessionCreatorByline'

describe('the App mark on a sidebar row', () => {
  it('names the App that opened the chat', () => {
    render(<SessionAppMark app="local-grant:g1" label="Notes Helper" />)
    const mark = screen.getByTestId('session-app-mark')
    const sentence = i18nT('pages.chatSidebar.opened_by_app', { name: 'Notes Helper' })
    expect(mark).toHaveAttribute('title', sentence)
    expect(mark).toHaveTextContent('Notes Helper')
    expect(screen.getByText(sentence)).toHaveClass('sr-only')
  })

  it('says an App opened it when the name is not known yet', () => {
    render(<SessionAppMark app="local-grant:g1" />)
    expect(screen.getByTestId('session-app-mark')).toHaveAttribute('title', i18nT('pages.chatSidebar.opened_by_an_app'))
  })

  it('shows no mark on a chat no grant opened', () => {
    for (const app of [undefined, null, '', 'notes-helper']) {
      expect(appMarkText(app, 'Notes Helper')).toBeNull()
    }
    const { container } = render(<SessionAppMark app="notes-helper" label="Notes Helper" />)
    expect(container).toBeEmptyDOMElement()
  })

  it('renders the name as text and shortens a long one', () => {
    const name = '<b>x</b>' + 'n'.repeat(60)
    render(<SessionAppMark app="local-grant:g1" label={name} />)
    const mark = screen.getByTestId('session-app-mark')
    expect(mark.querySelector('b')).toBeNull()
    expect(mark).toHaveAttribute('title', i18nT('pages.chatSidebar.opened_by_app', { name }))
    const shown = mark.querySelector('.truncate')?.textContent ?? ''
    expect(Array.from(shown)).toHaveLength(32)
    expect(shown.endsWith('…')).toBe(true)
  })
})
