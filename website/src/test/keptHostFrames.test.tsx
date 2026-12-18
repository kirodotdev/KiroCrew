/**
 * A sandbox-doc frame in a kept host starts over with a new document when the
 * host moves.
 *
 * The chat's side panel renders into a kept host that moves on every fold and
 * unfold, and a browser reloads an iframe that moves to a new parent. A
 * sandbox-doc URL is single-use, so the reload of a frame whose owner stayed
 * mounted lands on the gateway's 404. Each owner that can render in the panel
 * remounts on a move instead (`RemountOnHostMove`) and mints a new URL, as it
 * does when a surface mounts it anew. The MCP app frame's bridge is the same
 * class, crossed with the real breakpoint in ChatPage.sidePanelFold.test.tsx.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ReactElement } from 'react'
import { render, waitFor, cleanup } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { KeptHostMovesProvider } from '../components/AdoptPaneHost'
import WidgetFrame from '../components/WidgetFrame'
import { ArtifactBodyIframe } from '../components/ArtifactBody'
import { ThemeProvider } from '../hooks/useTheme'
import { api } from '../api/client'
import type { Artifact } from '../types'

const artifact = { slug: 's', name: 'Doc', kind: 'html', content: '<p>x</p>' } as unknown as Artifact
const frames: [string, ReactElement][] = [
  ['a widget', <WidgetFrame key="w" html="<p>w</p>" title="W" />],
  ['an artifact', <ArtifactBodyIframe key="a" artifact={artifact} slug="s" />],
]

let queryClient: QueryClient
beforeEach(() => {
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
})
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  queryClient.clear()
})

function inHost(moves: number, frame: ReactElement) {
  return (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <KeptHostMovesProvider value={moves}>{frame}</KeptHostMovesProvider>
      </ThemeProvider>
    </QueryClientProvider>
  )
}

/** The frame once it shows the document minted at `url`. */
async function frameShowing(container: HTMLElement, url: string): Promise<HTMLIFrameElement> {
  return waitFor(() => {
    const el = container.querySelector('iframe')
    expect(el?.getAttribute('src')).toBe(url)
    return el!
  })
}

describe('a sandbox-doc frame in a kept host', () => {
  it.each(frames)('gives %s a new frame and a new document when the host moves', async (_name, frame) => {
    const mint = vi.spyOn(api, 'sandboxDocUrl')
      .mockResolvedValueOnce({ url: '/sandbox-doc/first/tok' })
      .mockResolvedValueOnce({ url: '/sandbox-doc/second/tok' })
    const view = render(inHost(1, frame))
    const before = await frameShowing(view.container, '/sandbox-doc/first/tok')

    view.rerender(inHost(2, frame))
    const after = await frameShowing(view.container, '/sandbox-doc/second/tok')
    expect(after).not.toBe(before)
    expect(mint).toHaveBeenCalledTimes(2)
  })

  it.each(frames)('keeps %s and its document while the host stays put', async (_name, frame) => {
    const mint = vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/only/tok' })
    const view = render(inHost(1, frame))
    const before = await frameShowing(view.container, '/sandbox-doc/only/tok')

    view.rerender(inHost(1, frame))
    expect(view.container.querySelector('iframe')).toBe(before)
    expect(mint).toHaveBeenCalledTimes(1)
  })
})
