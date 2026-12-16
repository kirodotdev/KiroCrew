/**
 * A chat widget's "Open in new tab" in a relayed crew pane. The pane is an opaque
 * document, so its tab is an opaque blob: page, which a served /sandbox-doc/
 * document's frame-ancestors refuses. There the tab keeps the widget as srcdoc
 * (the pane's own policy keeps inline script), scrubbed of the pane's base, and
 * opens inside the click with nothing minted for it.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const PANE = '/instance-pane/cap123'

vi.mock('../lib/basePath', async (importOriginal) => {
  const real = await importOriginal<typeof import('../lib/basePath')>()
  return {
    ...real,
    isRelayedPane: () => true,
    withoutPaneBase: (html: string) => real.withoutPaneBase(html, PANE),
  }
})

import WidgetFrame from '../components/WidgetFrame'
import { ThemeProvider } from '../hooks/useTheme'
import { api, ApiError } from '../api/client'

const wrap = (ui: ReactNode) =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ThemeProvider>{ui}</ThemeProvider>
    </QueryClientProvider>,
  )

beforeEach(() => {
  vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/test/tok' })
  vi.spyOn(api, 'artifact').mockRejectedValue(new ApiError(404, 'missing'))
  vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:null/popout')
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('WidgetFrame pop-out in a relayed crew pane', () => {
  it('opens the tab in the click with the widget as srcdoc, scrubbed of the pane base, and mints nothing for it', async () => {
    let wrapper = ''
    const realBlob = window.Blob
    vi.spyOn(window, 'Blob' as never).mockImplementation(function (...args: unknown[]) {
      const parts = args[0] as BlobPart[]
      if (typeof parts[0] === 'string') wrapper = parts[0] as string
      return new realBlob(parts, args[1] as BlobPropertyBag | undefined)
    })
    const open = vi.spyOn(window, 'open').mockReturnValue({} as Window)
    const html = `<p>hi</p><img src="${PANE}/assets/x.png">`
    const { container } = wrap(<WidgetFrame html={html} title="T" />)
    await waitFor(() => expect(container.querySelector('iframe')).not.toBeNull())
    const mints = vi.mocked(api.sandboxDocUrl).mock.calls.length

    const button = container.querySelector('button[aria-label="Open in new tab"]') as HTMLButtonElement
    await act(async () => {
      button.click()
      // Synchronous in the click.
      expect(open).toHaveBeenCalledWith('blob:null/popout', '_blank')
    })
    const parsed = new DOMParser().parseFromString(wrapper, 'text/html')
    const frame = parsed.querySelector('iframe')!
    const doc = frame.getAttribute('srcdoc')!
    expect(doc).toContain('<p>hi</p>')
    expect(doc).not.toContain(PANE)
    expect(frame.hasAttribute('data-popout-frame')).toBe(false)
    expect(parsed.querySelector('script[data-popout-frame-loader]')).toBeNull()
    expect(vi.mocked(api.sandboxDocUrl).mock.calls.length).toBe(mints)
  })
})
