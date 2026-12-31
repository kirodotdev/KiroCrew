/**
 * The page's guide is loaded on first use, so it can arrive after the person
 * has gone on typing somewhere else: it takes the keyboard only from the button
 * that started it.
 */
import { it, expect, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { AppGuide } from '../app-sdk/appGuide'
import AppGuideHost from './AppGuideHost'
import { GUIDE_TARGET_WAIT_MS } from './useGuideStepTracker'

const load = vi.hoisted(() => {
  let arrive: () => void = () => {}
  const arrived = new Promise<void>((resolve) => { arrive = resolve })
  return { arrived, arrive: () => arrive() }
})
vi.mock('./PageGuide', async (original) => {
  await load.arrived
  return original()
})

// Behind the React.lazy import of PageGuide, which a full concurrent run can
// starve past the default wait.
const LAZY_IMPORT_MS = 15_000

it('leaves the keyboard in the field the person moved to while it loaded', async () => {
  function Page() {
    const [step, setStep] = useState<number | null>(null)
    return (
      <>
        <input aria-label="draft" />
        <button type="button" onClick={() => setStep(0)}>Show me around</button>
        <AppGuide steps={[{ target: 'filter', text: 'Pick a month here.' }]} step={step} onStep={setStep} />
      </>
    )
  }
  render(<AppGuideHost app="ledger-lens" displayName="Ledger Lens" active><Page /></AppGuideHost>)
  const button = screen.getByText('Show me around')
  button.focus()
  fireEvent.click(button)
  const draft = screen.getByLabelText('draft')
  draft.focus()
  load.arrive()
  // The control is not on the page, so the card shows once that wait is over.
  await waitFor(() => expect(screen.getByTestId('guide-pill').className).not.toContain('invisible'), { timeout: LAZY_IMPORT_MS + GUIDE_TARGET_WAIT_MS })
  expect(document.activeElement).toBe(draft)
}, 3 * LAZY_IMPORT_MS)
