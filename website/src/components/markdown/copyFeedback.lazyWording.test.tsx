import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, fireEvent, act } from '@testing-library/react'
import { useBubbleCuedCopy, useTitleCuedCopy } from './copyFeedback'
import { copyToClipboard } from '../../utils/clipboard'

vi.mock('../../utils/clipboard', () => ({
  copyToClipboard: vi.fn().mockResolvedValue(true),
}))

/**
 * A chip renders on every re-render of its message and a refused copy is rare,
 * so a refusal worded by a function is worded only while that refusal shows.
 */

beforeEach(() => {
  vi.mocked(copyToClipboard).mockReset()
})

function TitleChip({ word }: { word: () => string }) {
  const { press, failureBubble } = useTitleCuedCopy('src/a.ts', word)
  return <><button onClick={e => press(e.currentTarget)}>chip</button>{failureBubble}</>
}

function BubbleChip({ word }: { word: () => string }) {
  const { press, bubble } = useBubbleCuedCopy('key-1', 'hint', word)
  return <><button onClick={e => press(e.currentTarget)}>chip</button>{bubble}</>
}

describe.each([['title-cued', TitleChip], ['bubble-cued', BubbleChip]] as const)('%s copy refusal wording', (_name, Chip) => {
  it('is not worded on render, nor on a copy that lands', async () => {
    vi.mocked(copyToClipboard).mockResolvedValue(true)
    const word = vi.fn(() => 'Couldn’t copy a.ts')
    const { rerender, getByRole, queryByTestId } = render(<Chip word={word} />)
    rerender(<Chip word={word} />)
    await act(async () => { fireEvent.click(getByRole('button', { name: 'chip' })) })
    expect(copyToClipboard).toHaveBeenCalledTimes(1)
    expect(queryByTestId('md-chip-copy-error')).toBeNull()
    expect(word).not.toHaveBeenCalled()
  })

  it('is worded once a copy is refused', async () => {
    vi.mocked(copyToClipboard).mockResolvedValue(false)
    const word = vi.fn(() => 'Couldn’t copy a.ts')
    const { getByRole, findByTestId } = render(<Chip word={word} />)
    await act(async () => { fireEvent.click(getByRole('button', { name: 'chip' })) })
    expect(await findByTestId('md-chip-copy-error')).toHaveTextContent('Couldn’t copy a.ts')
    expect(word).toHaveBeenCalled()
  })
})
