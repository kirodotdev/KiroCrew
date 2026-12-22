/**
 * The page's guide is loaded on first use. When that load fails, the guide ends
 * and the app's page keeps what the person typed.
 */
import { it, expect, vi, afterEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { AppGuide } from '../app-sdk/appGuide'
import AppGuideHost from './AppGuideHost'

vi.mock('./PageGuide', () => ({ default: () => { throw new Error('the guide did not load') } }))

afterEach(() => { vi.restoreAllMocks() })

it('ends the guide and leaves the page as it is', async () => {
  vi.spyOn(console, 'error').mockImplementation(() => {})
  const onStep = vi.fn()
  function Page() {
    const [step, setStep] = useState<number | null>(null)
    return (
      <>
        <input aria-label="draft" />
        <button type="button" onClick={() => setStep(0)}>Show me around</button>
        <AppGuide steps={[{ target: 'filter', text: 'Pick a month here.' }]} step={step} onStep={(next, finished) => { onStep(next, finished); setStep(next) }} />
      </>
    )
  }
  render(<AppGuideHost app="ledger-lens" displayName="Ledger Lens" active><Page /></AppGuideHost>)
  const draft = screen.getByLabelText<HTMLInputElement>('draft')
  fireEvent.change(draft, { target: { value: 'half typed' } })
  fireEvent.click(screen.getByText('Show me around'))
  await waitFor(() => expect(onStep).toHaveBeenCalledWith(null, false))
  expect(onStep).toHaveBeenCalledTimes(1)
  expect(screen.getByLabelText('draft')).toBe(draft)
  expect(draft.value).toBe('half typed')
})
