import { describe, expect, it } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { SessionMessageCard } from '../pages/chat/SessionMessageCard'

const sender = { key: 'chat-1', title: 'Conductor' }
const recipient = { key: 'chat-2', title: 'Worker' }

describe('SessionMessageCard body line breaks', () => {
  it('keeps each line of a sent message written one item per line, as the recipient sees it', () => {
    render(<SessionMessageCard sender={sender} recipient={recipient} body={'Fix the test\nOpen the PR\nReport back'} />)
    fireEvent.click(screen.getByRole('button', { expanded: false }))
    const body = screen.getByTestId('session-card-body')
    expect(body.querySelectorAll('br').length).toBe(2)
    const parts = [...(body.querySelector('p')?.childNodes ?? [])]
      .map(n => (n.nodeName === 'BR' ? '<br>' : (n.textContent ?? '').trim()))
      .filter(Boolean)
    expect(parts).toEqual(['Fix the test', '<br>', 'Open the PR', '<br>', 'Report back'])
  })

  it('keeps blank-line paragraphs and lists as they were', () => {
    render(<SessionMessageCard sender={sender} recipient={recipient} body={'First.\n\n- one\n- two'} />)
    const body = screen.getByTestId('session-card-body')
    expect(body.querySelectorAll('p').length).toBe(1)
    expect([...body.querySelectorAll('li')].map(li => li.textContent)).toEqual(['one', 'two'])
    expect(body.querySelectorAll('br').length).toBe(0)
  })
})
