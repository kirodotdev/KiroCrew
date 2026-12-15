/**
 * The query-error banner's re-arm: a new load failure shows the banner again
 * after a Dismiss, and a Dismiss made right after the render that shows it
 * keeps it closed. The harness dismisses from a layout effect, which runs after
 * that commit and before its passive effects, the gap an effect-based re-arm
 * would undo.
 */
import { describe, it, expect } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import { useLayoutEffect, useRef } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { useAppActions } from './useAppActions'

function Harness({ appsError, registryError, dismissOnShow }: {
  appsError: Error | null; registryError: Error | null; dismissOnShow: boolean
}) {
  const { displayError, dismissError } = useAppActions({
    apps: [], browseApps: [], appsError, registryError,
    announceAppsChanged: () => {}, sources: [], registriesUnknown: false,
  })
  // One Dismiss, as a person makes: a banner that comes back stays visible.
  const dismissed = useRef(false)
  useLayoutEffect(() => {
    if (dismissOnShow && displayError && !dismissed.current) { dismissed.current = true; dismissError() }
  })
  return <div data-testid="banner">{displayError}</div>
}

function setup() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const ui = (props: Parameters<typeof Harness>[0]) => (
    <QueryClientProvider client={qc}>
      <MemoryRouter><Harness {...props} /></MemoryRouter>
    </QueryClientProvider>
  )
  const view = render(ui({ appsError: null, registryError: null, dismissOnShow: false }))
  return { rerender: (props: Parameters<typeof Harness>[0]) => act(() => { view.rerender(ui(props)) }) }
}

describe('useAppActions query-error banner', () => {
  it('a new failure re-arms the banner after a Dismiss', () => {
    const { rerender } = setup()
    rerender({ appsError: new Error('first'), registryError: null, dismissOnShow: true })
    expect(screen.getByTestId('banner').textContent).toBe('')
    rerender({ appsError: new Error('second'), registryError: null, dismissOnShow: false })
    expect(screen.getByTestId('banner').textContent).toBe('second')
  })

  it('a Dismiss right after a new failure shows stays dismissed', () => {
    const { rerender } = setup()
    rerender({ appsError: null, registryError: new Error('registry down'), dismissOnShow: true })
    expect(screen.getByTestId('banner').textContent).toBe('')
  })

  it('a re-render with the same failure does not re-arm it', () => {
    const { rerender } = setup()
    const err = new Error('same')
    rerender({ appsError: err, registryError: null, dismissOnShow: true })
    rerender({ appsError: err, registryError: null, dismissOnShow: false })
    expect(screen.getByTestId('banner').textContent).toBe('')
  })
})
