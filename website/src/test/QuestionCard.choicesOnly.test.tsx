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

  it('shows a script whole, with its lines and its hidden characters', () => {
    const script = `js if (a) {\n  b()\u202e\n}\n${'x'.repeat(19000)}end`
    render(<QuestionCard questions={[{ ...browserCard[0], question: script }]} askId="a1" onSubmit={vi.fn()} />)
    const shown = screen.getByTestId('step-script-text')
    expect(shown.className).toContain('whitespace-pre-wrap')
    expect(shown.className).toContain('font-mono')
    expect(shown.textContent).toContain('if (a) {\n  b()')
    expect(shown.textContent).not.toContain('\u202e')
    expect(shown.textContent!.length).toBeGreaterThan(19000)
  })

  it('has a height in every window, and scrolls as a whole down to its buttons', () => {
    const { container } = render(<QuestionCard questions={browserCard} askId="a1" onSubmit={vi.fn()} />)
    const card = container.querySelector('.glass-accent')!
    // `100vh - 16rem` alone is nothing at 256 px, as on a page zoomed to 400%.
    expect(card.className).toMatch(/max-h-\[min\(70vh,max\(.*,3rem\)\)\]/)
    const scroller = screen.getByRole('button', { name: /Deny/ }).closest('.overflow-y-auto')!
    expect(scroller).toContainElement(screen.getByText('Submit').closest('button'))
    expect(scroller).toContainElement(screen.getByRole('region', { name: browserCard[0].header }))
  })

  it('gives its opened script more height than a closed one has, in every window', () => {
    const tall = vi.spyOn(Element.prototype, 'scrollHeight', 'get').mockReturnValue(920)
    render(<QuestionCard questions={browserCard} askId="a1" onSubmit={vi.fn()} />)
    const box = screen.getByRole('region', { name: browserCard[0].header })
    const closedAtMost = Number(/clamp\(.*,([\d.]+)rem\)\]/.exec(box.className)?.[1])
    fireEvent.click(screen.getByRole('button', { name: 'Show more' }))
    const openAtLeast = Number(/max-h-\[max\(([\d.]+)rem,/.exec(box.className)?.[1])
    tall.mockRestore()
    expect(openAtLeast).toBeGreaterThan(closedAtMost)
  })

  it('shows the short words of its choices in a narrow window', () => {
    const options = [{ label: 'Allow', description: 'This step runs a script. It asks each time.', short: 'This step runs a script.' }, { label: 'Deny' }]
    const card = () => render(<QuestionCard questions={[{ ...browserCard[0], options }]} askId="a1" onSubmit={vi.fn()} />)
    const { unmount } = card()
    expect(screen.getByRole('button', { name: /Allow/ })).toHaveTextContent('It asks each time.')
    unmount()
    const wide = window.matchMedia
    window.matchMedia = ((query: string) => ({ matches: query.includes('max-width: 767px'), media: query, addEventListener: () => {}, removeEventListener: () => {} })) as never
    try {
      card()
      expect(screen.getByRole('button', { name: /Allow/ }).textContent).toBe('AllowThis step runs a script.')
    } finally {
      window.matchMedia = wide
    }
  })

  it('answers a script under its own text', () => {
    const onSubmit = vi.fn()
    const script = 'js b()\u202e'
    render(<QuestionCard questions={[{ ...browserCard[0], question: script }]} askId="a1" onSubmit={onSubmit} />)
    fireEvent.click(screen.getByText('Allow'))
    fireEvent.click(screen.getByText('Submit').closest('button')!)
    expect(onSubmit).toHaveBeenCalledWith({ [script]: 'Allow' })
  })
})
