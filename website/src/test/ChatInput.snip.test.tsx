import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent } from '@testing-library/react'
import { renderWithProviders } from './helpers'

// Toggle capture support and input capability per test.
const h = vi.hoisted(() => ({ supported: true, mobile: false, touch: false }))
vi.mock('../hooks/useScreenSnip', () => ({ isScreenSnipSupported: () => h.supported }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => h.mobile }))
vi.mock('../utils/isTouchDevice', () => ({ isTouchDevice: () => h.touch }))
vi.mock('../api/client', () => ({ api: new Proxy({}, { get: () => vi.fn() }) }))

import ChatInput from '../components/ChatInput'

const base = { value: '', onChange: vi.fn(), onSend: vi.fn(), onUploadFiles: vi.fn() }
const openPlusMenu = () => fireEvent.click(screen.getByTitle('Add files & options'))
const snipItem = () => screen.queryByRole('button', { name: /screenshot/i })

beforeEach(() => {
  h.supported = true
  h.mobile = false
  h.touch = false
})

describe('ChatInput screenshot action', () => {
  it('shows Screenshot in the + menu and fires onScreenshot when screen capture is supported', () => {
    const onScreenshot = vi.fn()
    renderWithProviders(<ChatInput {...base} onScreenshot={onScreenshot} isMac={false} />)
    openPlusMenu()
    const btn = snipItem()
    expect(btn).toBeInTheDocument()
    fireEvent.click(btn!)
    expect(onScreenshot).toHaveBeenCalledTimes(1)
  })

  it('shows Screenshot as a native macOS fallback when capture is unsupported', () => {
    h.supported = false
    renderWithProviders(<ChatInput {...base} onScreenshot={vi.fn()} isMac={true} />)
    openPlusMenu()
    expect(snipItem()).toBeInTheDocument()
  })

  it('hides Screenshot when capture is unsupported and not macOS', () => {
    h.supported = false
    renderWithProviders(<ChatInput {...base} onScreenshot={vi.fn()} isMac={false} />)
    openPlusMenu()
    expect(snipItem()).toBeNull()
  })

  // "+" is one menu on every host. On touch it offers no Screenshot,
  // and its upload tile is named for the phone's own picker.
  it.each([
    ['mobile', true], ['touch', true], ['mobile', false], ['touch', false],
  ] as const)('keeps the + menu without Screenshot on %s (collapsible: %s)', (kind, collapsible) => {
    h[kind] = true
    const { container } = renderWithProviders(<ChatInput {...base} collapsible={collapsible} onScreenshot={vi.fn()} isMac={true} />)
    expect(container.querySelector('label[aria-label="Attach files"]')).toBeNull()
    openPlusMenu()
    expect(screen.getByText('Photo or file')).toBeInTheDocument()
    expect(screen.queryByText('Upload file')).toBeNull()
    expect(snipItem()).toBeNull()
  })
})
