import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
/* Plain DOM for framer-motion, as QuestionCard.test.tsx does: the exit animation
   would keep a leaving page mounted and make these checks depend on timing. */
vi.mock('framer-motion', async () => {
  const React = await import('react')
  const FRAMER_PROPS = new Set([
    'layout', 'layoutId', 'initial', 'animate', 'exit', 'transition',
    'variants', 'custom', 'whileHover', 'whileTap', 'onAnimationComplete',
  ])
  const cache = new Map<string, unknown>()
  const make = (tag: string) =>
    React.forwardRef((props: Record<string, unknown>, ref: React.Ref<unknown>) => {
      const clean: Record<string, unknown> = {}
      for (const k of Object.keys(props)) {
        if (k === 'children' || FRAMER_PROPS.has(k)) continue
        clean[k] = props[k]
      }
      return React.createElement(tag, { ...clean, ref }, props.children as React.ReactNode)
    })
  return {
    motion: new Proxy({}, {
      get: (_t, tag: string) => {
        if (!cache.has(tag)) cache.set(tag, make(tag))
        return cache.get(tag)
      },
    }),
    AnimatePresence: ({ children }: { children?: React.ReactNode }) =>
      React.createElement(React.Fragment, null, children),
    useReducedMotion: () => false,
  }
})

import QuestionCard from '../components/QuestionCard'

/* The gateway's browser step card (browser_card_ask.card_questions): only a
   choice answers it, so it draws no free-text box. */
const browserCard = [{
  question: 'js document.title',
  header: 'Browser js',
  options: [
    { label: 'Allow', description: 'This step runs a script.' },
    { label: 'Trust example.com for this chat: read, click, type, upload and run scripts' },
    { label: 'Deny' },
  ],
  multiSelect: false,
  choicesOnly: true,
}]

describe('QuestionCard with choicesOnly', () => {
  it('draws no free-text box', () => {
    render(<QuestionCard questions={browserCard} askId="a1" onSubmit={vi.fn()} />)
    expect(screen.queryByRole('textbox')).toBeNull()
    expect(screen.queryByPlaceholderText('Or type a custom answer...')).toBeNull()
  })

  it('submits the picked choice', () => {
    const onSubmit = vi.fn()
    render(<QuestionCard questions={browserCard} askId="a1" onSubmit={onSubmit} />)
    fireEvent.click(screen.getByText('Deny'))
    fireEvent.click(screen.getByText('Submit').closest('button')!)
    expect(onSubmit).toHaveBeenCalledWith({ 'js document.title': 'Deny' })
  })

  it('drops words a restored draft from an older build held', () => {
    const onSubmit = vi.fn()
    render(
      <QuestionCard
        questions={browserCard}
        askId="a1"
        onSubmit={onSubmit}
        draftAnswers={{ 'js document.title': 'yes go ahead' }}
      />,
    )
    // The words are no answer: Submit stays locked until a choice is pressed.
    expect(screen.getByText('Submit').closest('button')).toBeDisabled()
    fireEvent.click(screen.getByText('Allow'))
    fireEvent.click(screen.getByText('Submit').closest('button')!)
    expect(onSubmit).toHaveBeenCalledWith({ 'js document.title': 'Allow' })
  })

  it('keeps the box on every other question card', () => {
    const [plain] = browserCard
    render(<QuestionCard questions={[{ ...plain, choicesOnly: undefined }]} askId="a1" onSubmit={vi.fn()} />)
    expect(screen.getByPlaceholderText('Or type a custom answer...')).toBeTruthy()
  })
})
