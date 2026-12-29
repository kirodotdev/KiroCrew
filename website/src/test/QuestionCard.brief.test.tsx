/**
 * QuestionCard draws the asker's decision brief per option: the recommended
 * option carries a "Recommended" badge and its reason, each option its
 * consequence, both read out with the option. A card that sends none of it
 * renders as it always did.
 */
import { describe, expect, it } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import QuestionCard from '../components/QuestionCard'

const BASE = [{ question: 'Ship the late fixes?', options: [{ label: 'Ship both' }, { label: 'Hold them' }] }]
const BRIEFED = [{
  question: 'Ship the late fixes?',
  recommended: 'Ship both',
  recommended_reason: 'Nothing is lost, and nothing interrupts.',
  options: [
    { label: 'Ship both', consequence: 'The release moves one day later.' },
    { label: 'Hold them', consequence: 'Users keep the bug for two more weeks.' },
  ],
}]

describe('QuestionCard brief', () => {
  it('marks the recommended option in words, with its reason, and names each consequence', () => {
    render(<QuestionCard questions={BRIEFED} onSubmit={() => {}} />)
    const keep = screen.getByRole('button', { name: /Ship both/ })
    expect(within(keep).getByText('Recommended')).toBeInTheDocument()
    expect(keep).toHaveAccessibleName('Ship both Recommended')
    expect(keep).toHaveAccessibleDescription('Nothing is lost, and nothing interrupts. The release moves one day later.')
    const drop = screen.getByRole('button', { name: 'Hold them' })
    expect(within(drop).queryByText('Recommended')).toBeNull()
    expect(drop).toHaveAccessibleDescription('Users keep the bug for two more weeks.')
  })

  it('ignores a recommendation that names no option', () => {
    render(<QuestionCard questions={[{ ...BRIEFED[0], recommended: 'Something else' }]} onSubmit={() => {}} />)
    expect(screen.queryByText('Recommended')).toBeNull()
    expect(screen.queryByTestId('question-option-reason')).toBeNull()
  })

  it('draws no new node for a card with none of the fields', () => {
    const { container } = render(<QuestionCard questions={BASE} onSubmit={() => {}} />)
    expect(screen.queryByText('Recommended')).toBeNull()
    expect(container.querySelector('[data-testid="question-option-reason"], [data-testid="question-option-consequence"]')).toBeNull()
    for (const option of screen.getAllByRole('button', { pressed: false })) expect(option).not.toHaveAttribute('aria-describedby')
  })
})
