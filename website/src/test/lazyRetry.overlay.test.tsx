/**
 * The `overlay` layout: a part drawn over the page (first run's chapters) shows
 * a failed load as a notice floating in the page's corner, outside the layout,
 * with Try Again, Reload page and a dismiss. Try Again imports the chunk again
 * and brings the notice back if that fails too.
 */
import '../i18n/all'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

import { lazyRetry } from '../components/lazyRetry'
import { i18nT } from '../i18n/t'

/** A named ceiling for the lazy import, its rejection and the boundary's commit on a loaded worker. */
const CHUNK_SETTLE_TIMEOUT_MS = 5000

const chunk = { fail: true, imports: 0 }

function load() {
  chunk.imports += 1
  if (chunk.fail) return Promise.reject(new TypeError('Importing a module script failed.'))
  return Promise.resolve({ default: () => <div data-testid="part-loaded" /> })
}

beforeEach(() => {
  chunk.fail = true
  chunk.imports = 0
  // React logs the caught render error; the boundary handling it is the point.
  vi.spyOn(console, 'error').mockImplementation(() => {})
})
afterEach(() => { vi.restoreAllMocks() })

const tryAgainName = () => i18nT('components.errorBoundary.try_again')

describe('lazyRetry overlay layout', () => {
  it('floats the notice outside the host, and Try Again imports again', async () => {
    const Part = lazyRetry(load, { layout: 'overlay', title: () => 'The part could not load.', scope: 'test-part' })
    const { container } = render(<div data-testid="host"><Part /></div>)

    const tryAgain = await screen.findByRole('button', { name: tryAgainName() }, { timeout: CHUNK_SETTLE_TIMEOUT_MS })
    expect(screen.getByText('The part could not load.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: i18nT('components.errorBoundary.reload_page') })).toBeInTheDocument()
    expect(screen.getByTestId('host'), 'the notice takes no place in the layout').toBeEmptyDOMElement()
    expect(container.contains(tryAgain)).toBe(false)
    expect(tryAgain.closest('.fixed')).not.toBeNull()

    chunk.fail = false
    fireEvent.click(tryAgain)
    expect(await screen.findByTestId('part-loaded', {}, { timeout: CHUNK_SETTLE_TIMEOUT_MS })).toBeInTheDocument()
    expect(chunk.imports, 'Try Again runs the import again').toBe(2)
  })

  it('can be dismissed, and a later failure shows it again', async () => {
    const Part = lazyRetry(load, { layout: 'overlay', title: () => 'The part could not load.', scope: 'test-part' })
    render(<Part />)

    const tryAgain = await screen.findByRole('button', { name: tryAgainName() }, { timeout: CHUNK_SETTLE_TIMEOUT_MS })
    fireEvent.click(tryAgain)
    // Fails again: the notice comes back for the new failure.
    await screen.findByRole('button', { name: tryAgainName() }, { timeout: CHUNK_SETTLE_TIMEOUT_MS })
    expect(chunk.imports).toBe(2)

    fireEvent.click(screen.getByRole('button', { name: i18nT('components.errorNotice.dismiss') }))
    expect(screen.queryByText('The part could not load.')).toBeNull()
  })
})
