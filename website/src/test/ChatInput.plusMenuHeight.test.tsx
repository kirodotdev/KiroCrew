import { fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ChatInput from '../components/ChatInput'
import { PLUS_MENU_MORE_BELOW_MASK } from '../components/chat-input/attach'
import { defaultProps } from './ChatInputTestUtils'
import { renderWithProviders } from './helpers'

const viewport = vi.hoisted(() => ({ mobile: true }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => viewport.mobile }))
vi.mock('../utils/isTouchDevice', () => ({ isTouchDevice: () => viewport.mobile }))

const MASK_CLASS = PLUS_MENU_MORE_BELOW_MASK.split(' ')[0]
const SCROLLER = 'composer-add-menu-scroller'

/** Pixels of menu content below the scroller's fold; jsdom does no layout. */
let hiddenBelow = 0

/** Delivers once after observing the menu's scroller, as a browser's first
 *  observation does; every other observer in the composer stays inert. */
class FirstDeliveryObserver {
  constructor(private readonly cb: ResizeObserverCallback) {}
  observe(target: Element) {
    if ((target as HTMLElement).dataset.testid !== SCROLLER) return
    queueMicrotask(() => this.cb([], this as unknown as ResizeObserver))
  }
  unobserve() {}
  disconnect() {}
}

const proto = HTMLElement.prototype
const saved = {
  scrollHeight: Object.getOwnPropertyDescriptor(proto, 'scrollHeight'),
  clientHeight: Object.getOwnPropertyDescriptor(proto, 'clientHeight'),
}

beforeEach(() => {
  hiddenBelow = 0
  vi.stubGlobal('ResizeObserver', FirstDeliveryObserver)
  Object.defineProperty(proto, 'clientHeight', { configurable: true, get() { return 200 } })
  Object.defineProperty(proto, 'scrollHeight', {
    configurable: true,
    get(this: HTMLElement) { return 200 + (this.dataset.testid === SCROLLER ? hiddenBelow : 0) },
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  for (const [k, d] of Object.entries(saved)) {
    if (d) Object.defineProperty(proto, k, d)
    else delete (proto as unknown as Record<string, unknown>)[k]
  }
})

function openMenu({ width, height, top }: { width: number; height: number; top: number }) {
  vi.stubGlobal('innerWidth', width)
  vi.stubGlobal('innerHeight', height)
  renderWithProviders(<ChatInput {...defaultProps} onUploadFiles={vi.fn()} />)
  const trigger = screen.getByTitle('Add files & options')
  vi.spyOn(trigger, 'getBoundingClientRect').mockReturnValue(new DOMRect(24, top, 32, 32))
  fireEvent.click(trigger)
}

describe('ChatInput + menu height', () => {
  it.each([
    { name: 'landscape phone', width: 667, height: 375, top: 220, maxHeight: 204, mobile: true },
    { name: 'desktop', width: 1280, height: 800, top: 700, maxHeight: 684, mobile: false },
    { name: 'trigger near the top edge', width: 667, height: 375, top: 12, maxHeight: 0, mobile: true },
  ])('bounds scrolling by the room above the trigger on $name', async ({ width, height, top, maxHeight, mobile }) => {
    viewport.mobile = mobile
    openMenu({ width, height, top })

    const upload = await screen.findByText(mobile ? 'Photo or file' : 'Upload file')
    const menu = upload.closest<HTMLDivElement>('.fixed')
    expect(menu).toHaveStyle({ bottom: `${height - top + 8}px` })
    expect(Number.parseFloat(menu!.style.maxHeight)).toBe(maxHeight)
    const scroller = screen.getByTestId(SCROLLER)
    expect(menu).toContainElement(scroller)
    expect(scroller).toHaveClass('overflow-y-auto', 'overscroll-contain')
  })

  it('fades the bottom on open while rows sit below the fold', async () => {
    viewport.mobile = true
    hiddenBelow = 120
    openMenu({ width: 667, height: 375, top: 220 })

    const scroller = await screen.findByTestId(SCROLLER)
    await waitFor(() => expect(scroller.className).toContain(MASK_CLASS))
    // The bordered, shadowed menu box itself is never masked.
    expect(scroller.closest<HTMLDivElement>('.fixed')!.className).not.toContain(MASK_CLASS)
  })

  it('shows no fade when the menu fits', async () => {
    viewport.mobile = false
    openMenu({ width: 1280, height: 800, top: 700 })

    const scroller = await screen.findByTestId(SCROLLER)
    // Let the observer's first delivery land before judging the class.
    await new Promise<void>(resolve => queueMicrotask(resolve))
    expect(scroller.className).not.toContain(MASK_CLASS)
  })
})
