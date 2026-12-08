import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import WarmBriefCard, { warmBriefOf } from '../components/chat/WarmBriefCard'
import type { ChatMessage } from '../types'

const briefRow = (body: string): ChatMessage => ({
  role: 'assistant',
  content: 'Back.',
  cls: 'msg msg-a',
  meta: { kind: 'warm_task_brief_result', fingerprint: 'fp', brief: { status: 'on_track', headline: 'Back.', body } },
})

describe('WarmBriefCard body line breaks', () => {
  it('keeps each line of a body written one item per line, as the assistant reply does', () => {
    render(<WarmBriefCard brief={warmBriefOf(briefRow('Fixed the test\nOpened the PR\nWaiting on CI'))!} />)
    const body = screen.getByTestId('warm-brief-body')
    expect(body.querySelectorAll('br').length).toBe(2)
    expect(body.querySelector('p')?.textContent).toBe('Fixed the test\nOpened the PR\nWaiting on CI')
  })

  it('keeps blank-line paragraphs and lists as they were', () => {
    render(<WarmBriefCard brief={warmBriefOf(briefRow('First.\n\n- one\n- two'))!} />)
    const body = screen.getByTestId('warm-brief-body')
    expect(body.querySelectorAll('p').length).toBe(1)
    expect([...body.querySelectorAll('li')].map(li => li.textContent)).toEqual(['one', 'two'])
    expect(body.querySelectorAll('br').length).toBe(0)
  })
})
