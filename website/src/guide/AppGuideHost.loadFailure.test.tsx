/**
 * The page's guide is loaded on first use. When that load fails, the guide ends
 * and the app's page keeps what the person typed; the next guide loads again.
 */
import { it, expect, vi, afterEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { AppGuide } from '../app-sdk/appGuide'
import AppGuideHost from './AppGuideHost'

// The first load of the guide's chunk fails; a later one gets a stand-in guide.
const load = vi.hoisted(() => ({ failures: 1 }))
vi.mock('./PageGuide', () => {
  if (load.failures > 0) {
    load.failures -= 1
    throw new Error('the guide did not load')
  }
  return { default: () => <p>the guide</p> }
})

// Each wait is behind the React.lazy import of PageGuide, which a full
// concurrent run can starve past the default wait.
const LAZY_IMPORT_MS = 15_000

afterEach(() => { vi.restoreAllMocks() })

it('ends the guide, leaves the page as it is, and loads again for the next one', async () => {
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
  await waitFor(() => expect(onStep).toHaveBeenCalledWith(null, false), { timeout: LAZY_IMPORT_MS })
  expect(onStep).toHaveBeenCalledTimes(1)
  expect(screen.getByLabelText('draft')).toBe(draft)
  expect(draft.value).toBe('half typed')

  fireEvent.click(screen.getByText('Show me around'))
  expect(await screen.findByText('the guide', {}, { timeout: LAZY_IMPORT_MS })).toBeTruthy()
  expect(onStep).toHaveBeenCalledTimes(1)
}, 3 * LAZY_IMPORT_MS)
