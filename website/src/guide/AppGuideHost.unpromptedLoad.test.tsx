/**
 * The page's guide is loaded through the unprompted chunk loader, so a chunk a
 * redeploy dropped never reloads the page under what the person typed (main.tsx
 * asks `isUnpromptedChunkError`; that side is in unpromptedChunkLoads.test.tsx).
 */
import { it, expect, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { AppGuide } from '../app-sdk/appGuide'
import AppGuideHost from './AppGuideHost'

const loader = vi.hoisted(() => ({
  loadPageGuide: vi.fn(async () => ({ default: () => <p>the guide</p> })),
}))
vi.mock('../components/unpromptedChunkLoads', () => loader)

// The wait is behind the React.lazy load, which a full concurrent run can starve.
const LAZY_IMPORT_MS = 15_000

it('loads the guide through the unprompted chunk loader', async () => {
  function Page() {
    const [step, setStep] = useState<number | null>(null)
    return (
      <>
        <button type="button" onClick={() => setStep(0)}>Show me around</button>
        <AppGuide steps={[{ target: 'filter', text: 'Pick a month here.' }]} step={step} onStep={(next) => setStep(next)} />
      </>
    )
  }
  render(<AppGuideHost app="ledger-lens" displayName="Ledger Lens" active><Page /></AppGuideHost>)
  expect(loader.loadPageGuide).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('Show me around'))
  expect(await screen.findByText('the guide', {}, { timeout: LAZY_IMPORT_MS })).toBeTruthy()
  expect(loader.loadPageGuide).toHaveBeenCalled()
}, 2 * LAZY_IMPORT_MS)
