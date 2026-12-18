/**
 * The chip that names the app which opened a chat on the Crew API: the whole sentence
 * is its accessible name and its tooltip, and it is a keyboard stop, so a name cut on
 * the sidebar row is still read out in full. Both variants cap their width; the header can also shrink.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { i18nT } from '../i18n/t'
import CrewChatAppChip from './CrewChatAppChip'

const APP = { id: 'grt_0123456789abcdef', name: 'Notely' }

describe('CrewChatAppChip', () => {
  it('names the app in a sentence a screen reader and a keyboard reach', () => {
    render(<CrewChatAppChip app={APP} />)
    const chip = screen.getByTestId('crew-chat-app-chip')
    const sentence = i18nT('pages.chatSidebar.crew_chat_opened_by', { name: 'Notely' })
    expect(sentence).toContain('Notely')
    expect(sentence).not.toMatch(/crew_chat_opened_by/)
    expect(chip).toHaveAttribute('role', 'note')
    expect(chip).toHaveAttribute('aria-label', sentence)
    expect(chip).toHaveAttribute('title', sentence)
    expect(chip).toHaveAttribute('tabindex', '0')
    // Says who opened it, so the row does not read as a tag named after the app.
    const shown = i18nT('pages.chatSidebar.crew_chat_by', { name: 'Notely' })
    expect(shown).not.toMatch(/crew_chat_by/)
    expect(shown).not.toBe('Notely')
    expect(chip).toHaveTextContent(shown)
  })

  it('bounds and shrinks the header chip while keeping the full accessible name', () => {
    const app = { ...APP, name: 'N'.repeat(80) }
    const { rerender } = render(<CrewChatAppChip app={app} />)
    expect(screen.getByTestId('crew-chat-app-chip')).toHaveClass('shrink-0', 'max-w-[9rem]')
    rerender(<CrewChatAppChip app={app} full />)
    const chip = screen.getByTestId('crew-chat-app-chip')
    expect(chip).toHaveClass('min-w-0', 'shrink', 'max-w-[16rem]')
    expect(chip).not.toHaveClass('shrink-0')
    const sentence = i18nT('pages.chatSidebar.crew_chat_opened_by', { name: app.name })
    expect(chip).toHaveAttribute('aria-label', sentence)
    expect(chip).toHaveAttribute('title', sentence)
    expect(chip.querySelector('.truncate')).toHaveTextContent(app.name)
  })
})
