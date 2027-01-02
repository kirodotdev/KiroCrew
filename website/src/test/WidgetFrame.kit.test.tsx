import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { render, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import WidgetFrame from '../components/WidgetFrame'
import { ThemeProvider } from '../hooks/useTheme'
import { api } from '../api/client'
import { D3_RUNTIME_PATH, PLOT_RUNTIME_PATH } from '../lib/vendorPaths'

vi.mock('../hooks/useNearViewport', () => ({ useNearViewport: () => true }))

// The kit's stylesheet and runtime are a chunk the frame imports the first time a
// kit fragment shows (hooks/useWidgetKit.ts -> lib/widgetKitAssets.ts). A cold
// vitest transform of that import can take seconds on a loaded runner.
const KIT_CHUNK_IMPORT_TIMEOUT_MS = 10_000
const RUNTIME_MARK = 'window.KC = {'
const CSS_MARK = '@layer theme, base, components, utilities;'

let queryClient: QueryClient
beforeEach(() => {
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/test/tok' })
})
afterEach(() => {
  queryClient.clear()
})

function widget(html: string) {
  return (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <WidgetFrame html={html} title="Example" />
      </ThemeProvider>
    </QueryClientProvider>
  )
}

function mintedDocument(): string {
  return vi.mocked(api.sandboxDocUrl).mock.calls[0][0]
}

describe('WidgetFrame widget kit', () => {
  it('builds a kc fragment once, with the kit stylesheet, runtime and chart libraries', async () => {
    const view = render(widget('<div class="kc"><h1>Plans</h1><div id="c"></div><script>KC.chart("#c", {})</script></div>'))
    // Behind the kit chunk's dynamic import (lib/widgetKitAssets.ts).
    await waitFor(() => expect(view.container.querySelector('iframe')).not.toBeNull(), { timeout: KIT_CHUNK_IMPORT_TIMEOUT_MS })
    await waitFor(() => expect(api.sandboxDocUrl).toHaveBeenCalledTimes(1))
    const doc = mintedDocument()
    expect(doc).toContain(CSS_MARK)
    expect(doc).toContain(RUNTIME_MARK)
    expect(doc).toContain(D3_RUNTIME_PATH)
    expect(doc).toContain(PLOT_RUNTIME_PATH)
  })

  it('builds a fragment without the root class as before, with no kit', async () => {
    const view = render(widget('<p>Ready</p>'))
    await waitFor(() => expect(api.sandboxDocUrl).toHaveBeenCalledTimes(1))
    expect(view.container.querySelector('iframe')).not.toBeNull()
    const doc = mintedDocument()
    expect(doc).toContain('<p>Ready</p>')
    expect(doc).not.toContain(CSS_MARK)
    expect(doc).not.toContain(RUNTIME_MARK)
    expect(doc).not.toContain(D3_RUNTIME_PATH)
  })

  it.each([
    '<pre>&lt;div class="kc"&gt; KC.chart</pre>',
    '<div data-class="kc">KC.chart</div>',
    '<div class="KC">KC.chart</div>',
  ])('does not load the kit for markup without a parsed kc token: %s', async html => {
    render(widget(html))
    await waitFor(() => expect(api.sandboxDocUrl).toHaveBeenCalledTimes(1))
    expect(mintedDocument()).not.toContain(RUNTIME_MARK)
    expect(mintedDocument()).not.toContain(CSS_MARK)
    expect(mintedDocument()).not.toContain(D3_RUNTIME_PATH)
  })

})
