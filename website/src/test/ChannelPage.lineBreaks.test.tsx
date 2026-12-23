import { describe, expect, it } from 'vitest'
import { screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { MessageBubble } from '../pages/ChannelPage'

const agents = [{ id: 'a1', role: 'Logs', state: 'idle', listenMode: 'all' }] as never

const message = (fromId: string, fromRole: string, content: string) => ({
  id: `m-${fromId}`,
  fromId,
  fromRole,
  content,
  msgType: 'broadcast' as const,
  timestamp: 1_800_000_000_000,
  replyCount: 0,
})

describe('Channel message line breaks', () => {
  it.each([
    ['the person', 'human', 'You'],
    ['an agent', 'a1', 'Logs'],
  ])('keeps each line of a message %s wrote one item per line', (_who, fromId, fromRole) => {
    const lines = ['Check the logs', 'Find the error', 'Post the line']
    renderWithProviders(<MessageBubble msg={message(fromId, fromRole, lines.join('\n'))} agents={agents} />)
    const para = screen.getByText(/Check the logs/).closest('p')
    expect(para?.querySelectorAll('br').length).toBe(lines.length - 1)
  })

  it('keeps blank-line paragraphs and lists as they were', () => {
    renderWithProviders(<MessageBubble msg={message('a1', 'Logs', 'First.\n\n- one\n- two')} agents={agents} />)
    const para = screen.getByText('First.').closest('p')
    expect(para?.querySelectorAll('br').length).toBe(0)
    expect(screen.getByText('one').tagName).toBe('LI')
  })
})

describe('Channel message files', () => {
  it('draws a local room message\'s picture from this computer and keeps its file link a link', () => {
    renderWithProviders(<MessageBubble msg={message('a1', 'Logs', '![shot](/home/u/x.png)\n\n[notes](/home/u/n.md)')} agents={agents} />)
    expect(screen.getByRole('img', { name: 'shot' })).toHaveAttribute('src', '/api/file-raw?path=%2Fhome%2Fu%2Fx.png')
    expect(screen.getByRole('link', { name: 'notes' }).tagName).toBe('A')
  })
})
