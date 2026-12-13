import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { i18nT } from '../i18n/t'

vi.mock('../guide/GuideContext', () => ({
  useGuide: () => ({
    guides: [
      { guide_id: 'g1', slot_key: 'slot-A', status: 'offered', actions: [], action_index: 0 },
      { guide_id: 'g2', slot_key: 'slot-A', status: 'completed', actions: [], action_index: 0 },
      { guide_id: 'g3', slot_key: 'slot-A', status: 'target_missing', actions: [], action_index: 0 },
    ],
    guidesLoaded: true,
    busy: false,
  }),
}))
vi.mock('../guide/GuideMateNote', () => ({ default: () => null }))
vi.mock('../guide/useGuideTitleVars', () => ({ useGuideTitleVars: () => undefined }))
vi.mock('../guide/guideEngine', () => { throw new Error('guide chunk unavailable') })
import GuideOfferCard from '../guide/GuideOfferCard'
import { loadedGuideEngine, useGuideEngineError } from '../guide/guideEngineLoader'

function ErrorProbe() {
  const error = useGuideEngineError()
  return <span data-testid="engine-error-state">{error?.message ?? ''}</span>
}

afterEach(() => { cleanup(); vi.restoreAllMocks() })

it('shows an engine failure beside the live guide and retries without handing off the draft', async () => {
  vi.spyOn(console, 'error').mockImplementation(() => {})
  const { rerender } = render(<><GuideOfferCard guideId="g1" slotKey="slot-A" /><ErrorProbe /></>)
  // Wait for guideEngineLoader -> import('./guideEngine') to reject and render the error.
  const notice = await screen.findByTestId('guide-engine-error', {}, { timeout: 5000 })
  expect(notice.getAttribute('role')).toBe('alert')
  expect(notice.textContent).toContain(i18nT('components.guideLayer.engine_load_failed_reload'))
  // The raw import error stays out of the notice.
  const errorText = screen.getByTestId('engine-error-state').textContent
  expect(errorText).not.toBe('')
  expect(notice.textContent).not.toContain(errorText)
  expect(screen.queryByRole('button', { name: i18nT('components.askAgent.ask_the_agent') })).toBeNull()
  expect(loadedGuideEngine()).toBeNull()
  // Reload page beside Try Again: a failed chunk keeps failing until the page reloads.
  const reload = vi.spyOn(window.location, 'reload').mockImplementation(() => {})
  fireEvent.click(screen.getByRole('button', { name: i18nT('components.errorBoundary.reload_page') }))
  expect(reload).toHaveBeenCalledTimes(1)

  // The shared load error must not create a notice for an unrelated card.
  rerender(<><GuideOfferCard guideId="other" slotKey="slot-A" /><ErrorProbe /></>)
  expect(screen.queryByTestId('guide-engine-error')).toBeNull()
  // An ended guide needs no engine: it still reads how it ended.
  rerender(<><GuideOfferCard guideId="g2" slotKey="slot-A" /><ErrorProbe /></>)
  expect(screen.queryByTestId('guide-engine-error')).toBeNull()
  expect(document.querySelector('[data-guide-status="completed"]')).not.toBeNull()
  // A started guide still needs the engine: it shows the notice, not "In progress".
  rerender(<><GuideOfferCard guideId="g3" slotKey="slot-A" /><ErrorProbe /></>)
  expect(screen.getByTestId('guide-engine-error')).not.toBeNull()
  rerender(<><GuideOfferCard guideId="g1" slotKey="slot-A" /><ErrorProbe /></>)

  const retryLoad = vi.fn(() => { throw new Error('guide chunk still unavailable') })
  vi.doMock('../guide/guideEngine', retryLoad)
  fireEvent.click(screen.getByRole('button', { name: i18nT('components.errorBoundary.try_again') }))
  // Wait for Try Again -> loadGuideEngine() -> import('./guideEngine') to invoke the mock.
  await waitFor(() => expect(retryLoad).toHaveBeenCalledTimes(1), { timeout: 5000 })
  expect(screen.getByTestId('guide-engine-error')).not.toBeNull()

  vi.doMock('../guide/guideEngine', () => ({ resolveGuideActions: () => ({ ok: true, actions: [] }) }))
  fireEvent.click(screen.getByRole('button', { name: i18nT('components.errorBoundary.try_again') }))
  // Wait for Try Again -> loadGuideEngine() -> import('./guideEngine') to resolve and render Start.
  await screen.findByTestId('guide-start', {}, { timeout: 5000 })
  expect(screen.queryByTestId('guide-engine-error')).toBeNull()
  expect(screen.getByTestId('engine-error-state').textContent).toBe('')
  expect(loadedGuideEngine()).not.toBeNull()
})
