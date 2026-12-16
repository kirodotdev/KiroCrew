import { describe, it, expect, beforeEach } from 'vitest'
import { screen, act } from '@testing-library/react'
import '../i18n/all'

import LazyComputerUseLiveView from '../components/LazyComputerUseLiveView'
import { renderWithProviders } from './helpers'
import { LAZY_ROUTE_CHUNK } from './lazyRouteChunk'

function pushFrame(detail: Record<string, unknown>) {
  window.dispatchEvent(new CustomEvent('kirocrew-computer-use-frame', { detail }))
}

// The view behind the loader is a lazy chunk: each wait for it uses LAZY_ROUTE_CHUNK.
describe('LazyComputerUseLiveView', () => {
  beforeEach(() => { localStorage.clear() })

  it('renders nothing, and loads nothing, until a frame or the toggle asks', async () => {
    const { container } = renderWithProviders(<LazyComputerUseLiveView />)
    await act(async () => { pushFrame({ format: 'jpeg' }) })
    expect(container.firstChild).toBeNull()
  })

  it('shows the frame that loaded it, not only the next one', async () => {
    renderWithProviders(<LazyComputerUseLiveView />)
    await act(async () => { pushFrame({ data: 'QUJD', format: 'jpeg', app: 'Safari' }) })
    const img = (await screen.findByAltText('Live desktop view', {}, LAZY_ROUTE_CHUNK)) as HTMLImageElement
    expect(img.src).toContain('data:image/jpeg;base64,QUJD')
    expect(screen.getByRole('dialog')).toHaveTextContent('Safari')
  })

  it('opens on the toggle with the empty state', async () => {
    renderWithProviders(<LazyComputerUseLiveView />)
    await act(async () => { window.dispatchEvent(new CustomEvent('kirocrew-toggle-computer-use-live')) })
    expect(await screen.findByText(/No desktop frames yet/, {}, LAZY_ROUTE_CHUNK)).toBeInTheDocument()
  })
})
