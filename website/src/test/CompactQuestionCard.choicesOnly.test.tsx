import { expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import CompactQuestionCard from '../components/CompactQuestionCard'

/* The desktop panel's card of a browser step: the person reads there what an Allow runs. */
it('shows a script with its lines and its hidden characters', () => {
  const script = `js if (a) {\n  b()\u202e // no\n}end`
  const options = [{ label: 'Allow' }, { label: 'Deny' }]
  const card = (choicesOnly?: boolean) => <CompactQuestionCard questions={[{ question: script, header: 'Browser js', options, choicesOnly }]} askId="a1" onSubmit={vi.fn()} />
  const { rerender } = render(card(true))
  const shown = screen.getByRole('region', { name: 'Browser js' })
  expect(shown).toHaveClass('whitespace-pre-wrap', 'font-mono', 'overflow-y-auto')
  expect(shown.textContent).toContain('if (a) {\n  b()')
  expect(shown.textContent).not.toContain('\u202e')
  expect(screen.getByTestId('compact-question-header')).toHaveTextContent('Browser js')
  rerender(card())
  expect(screen.queryByTestId('step-script')).toBeNull()
  expect(screen.getByTestId('compact-question-text')).toHaveClass('max-h-24')
})
