/** The deploy page's warning text is readable and its command rows are reachable.
 *
 *  Warning text drawn in `--warn` on the light warning wash is about 3:1, under
 *  the 4.5:1 that WCAG 1.4.3 asks of text this small. `--warn-text` is the token
 *  made for text on that wash. A command row scrolls sideways on a narrow
 *  screen, so it takes a tab stop (axe scrollable-region-focusable).
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import ArtifactDeployPage from '../pages/ArtifactDeployPage'

function wrapper({ children }: { children: React.ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return (
    <QueryClientProvider client={qc}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  )
}

beforeEach(() => {
  vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
    new Response(JSON.stringify({}), { status: 200, headers: { 'Content-Type': 'application/json' } }),
  )
})

describe('deploy page text', () => {
  it('draws the public-by-link warning in the warning text token', async () => {
    render(<ArtifactDeployPage />, { wrapper })
    const warning = await screen.findByText(/Published URLs are public-by-link/)
    const box = warning.parentElement as HTMLElement
    expect(box.getAttribute('style')).toContain('var(--warn-text)')
    expect(box.getAttribute('style')).not.toMatch(/color: var\(--warn\)/)
  })

  it('gives every sign-in command row a tab stop', async () => {
    render(<ArtifactDeployPage />, { wrapper })
    const toggle = (await screen.findByText(/Getting started \(one-time AWS setup\)/)).closest('[role="button"]') as HTMLElement
    if (toggle.getAttribute('aria-expanded') !== 'true') fireEvent.click(toggle)
    await waitFor(() => expect(screen.getAllByText(/aws configure sso/).length).toBeGreaterThan(0))
    const rows = Array.from(document.querySelectorAll('code')).filter(c => /aws configure/.test(c.textContent ?? ''))
    expect(rows.length).toBeGreaterThan(0)
    for (const row of rows) expect(row).toHaveAttribute('tabindex', '0')
  })
})
