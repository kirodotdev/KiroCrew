import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { icons } from 'lucide-react'
import WidgetFrame from '../components/WidgetFrame'
import { WidgetFrameProfileContext } from '../components/widgetFrameProfile'
import * as registry from '../components/appRegistryPrefetch'
import { setWidgetIconRegistryLoader } from '../lib/widgetIconRegistry'
import { ThemeProvider } from '../hooks/useTheme'
import { api } from '../api/client'
import { i18nT } from '../i18n/t'

vi.mock('../hooks/useNearViewport', () => ({ useNearViewport: () => true }))

function deferredRegistry() {
  let resolve!: (value: unknown) => void
  let reject!: (error: Error) => void
  const promise = new Promise<unknown>((pass, fail) => { resolve = pass; reject = fail })
  return { promise, resolve, reject }
}

let queryClient: QueryClient
let initialLoad: ReturnType<typeof deferredRegistry>
beforeEach(() => {
  initialLoad = deferredRegistry()
  vi.spyOn(registry, 'loadAppRegistry').mockReturnValue(initialLoad.promise)
  // main.tsx registers this loader in the dashboard.
  setWidgetIconRegistryLoader(() => registry.loadAppRegistry({ demanded: false }))
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/test/tok' })
})
afterEach(() => {
  queryClient.clear()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  setWidgetIconRegistryLoader(null)
})

function widget(count = 1) {
  return (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <WidgetFrameProfileContext.Provider value="welcome">
          {Array.from({ length: count }, (_, index) => (
            <div key={index} data-testid={`widget-${index}`}>
              <WidgetFrame html={`<i data-lucide="check"></i><p>Ready ${index}</p>`} title="Example" />
            </div>
          ))}
        </WidgetFrameProfileContext.Provider>
      </ThemeProvider>
    </QueryClientProvider>
  )
}

const chunkError = new Error('Icon registry unavailable')

describe('WidgetFrame icon readiness', () => {
  it('retains the placeholder and withholds document actions until icons settle', async () => {
    const view = render(widget())
    expect(view.getByText('Example')).toBeInTheDocument()
    expect(view.queryByRole('button', { name: i18nT('components.widgetFrame.download_as_html') })).toBeNull()
    expect(view.queryByRole('button', { name: i18nT('components.widgetFrame.open_in_new_tab') })).toBeNull()
    expect(view.container.querySelector('iframe')).toBeNull()
    expect(api.sandboxDocUrl).not.toHaveBeenCalled()

    await act(async () => { initialLoad.reject(chunkError) })
    await waitFor(() => expect(view.container.querySelector('iframe')).not.toBeNull())
    expect(view.getByRole('button', { name: i18nT('components.widgetFrame.download_as_html') })).toBeEnabled()
    expect(view.getByRole('button', { name: i18nT('components.widgetFrame.open_in_new_tab') })).toBeEnabled()
    const html = vi.mocked(api.sandboxDocUrl).mock.calls[0][0]
    expect(html).toContain('<p>Ready 0</p>')
    expect(html).toContain('data-lucide="check"')
  })

  it.each(['failed', 'ready'] as const)('keeps built frames intact while new frames share a retry that becomes %s', async outcome => {
    const view = render(widget())
    await act(async () => { initialLoad.reject(chunkError) })
    const first = view.getByTestId('widget-0')
    await waitFor(() => expect(first.querySelector('iframe')?.getAttribute('src')).toBe('/sandbox-doc/test/tok'))
    const iframe = first.querySelector('iframe')!
    const firstDocument = vi.mocked(api.sandboxDocUrl).mock.calls[0][0]

    const retry = deferredRegistry()
    vi.spyOn(registry, 'loadAppRegistry').mockReturnValueOnce(retry.promise)
    view.rerender(widget(3))
    const second = view.getByTestId('widget-1')
    const third = view.getByTestId('widget-2')
    expect(registry.loadAppRegistry).toHaveBeenCalledTimes(2)
    expect(first.querySelector('iframe')).toBe(iframe)
    expect(second.querySelector('iframe')).toBeNull()
    expect(third.querySelector('iframe')).toBeNull()
    expect(within(second).queryByRole('button', { name: i18nT('components.widgetFrame.download_as_html') })).toBeNull()
    expect(api.sandboxDocUrl).toHaveBeenCalledTimes(1)

    await act(async () => {
      if (outcome === 'failed') retry.reject(chunkError)
      else {
        vi.stubGlobal('__kirocrew_modules', { 'lucide-react': { icons } })
        retry.resolve({})
      }
    })
    await waitFor(() => expect(second.querySelector('iframe')?.getAttribute('src')).toBe('/sandbox-doc/test/tok'))
    await waitFor(() => expect(third.querySelector('iframe')?.getAttribute('src')).toBe('/sandbox-doc/test/tok'))
    expect(first.querySelector('iframe')).toBe(iframe)
    expect(iframe.getAttribute('src')).toBe('/sandbox-doc/test/tok')
    expect(api.sandboxDocUrl).toHaveBeenCalledTimes(3)
    expect(vi.mocked(api.sandboxDocUrl).mock.calls.filter(([html]) => html === firstDocument)).toHaveLength(1)
    const secondDocument = vi.mocked(api.sandboxDocUrl).mock.calls[1][0]
    expect(secondDocument.includes('class="lucide lucide-check"')).toBe(outcome === 'ready')
  })
})
