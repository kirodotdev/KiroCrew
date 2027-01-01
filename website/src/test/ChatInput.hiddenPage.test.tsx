import { act, screen } from '@testing-library/react'
import type { ComponentProps } from 'react'
import { expect, it, onTestFinished, vi } from 'vitest'
import ChatInput from '../components/ChatInput'
import type { ComposerSizer as Sizer } from '../components/chat-input/ComposerSizer'
import { renderWithProviders } from './helpers'

// The sizer hands its height to an animation, which writes it on a later frame.
// Here it says it at once.
vi.mock('../components/chat-input/ComposerSizer', async importOriginal => ({
  ...await importOriginal<typeof import('../components/chat-input/ComposerSizer')>(),
  ComposerSizer: ({ height, children }: ComponentProps<typeof Sizer>) => <div data-testid="sizer" data-height={String(height)}>{children}</div>,
}))

/**
 * A page hidden with `display: none` and shown again (a switch to another Crew
 * and back) gets its message box back as it was. The box has no size meanwhile,
 * and a draft wraps in a column of no width: taken for real, the box came back
 * as a strip and opened again, and the transcript above it moved with it.
 */
it('keeps the one-row message box while the page is hidden', () => {
  const observers: { cb: ResizeObserverCallback; targets: Element[]; self: ResizeObserver }[] = []
  vi.stubGlobal('ResizeObserver', class {
    private targets: Element[] = []
    constructor(cb: ResizeObserverCallback) { observers.push({ cb, targets: this.targets, self: this as unknown as ResizeObserver }) }
    observe(target: Element) { this.targets.push(target) }
    unobserve() {}
    disconnect() {}
  })
  let hidden = false
  const isBox = (el: Element) => el.getAttribute('data-testid') === 'input-wrapper'
  const width = vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockImplementation(function (this: HTMLElement) { return isBox(this) && !hidden ? 600 : 0 })
  const rect = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) { return { height: isBox(this) && !hidden ? 46 : 0 } as DOMRect })
  const text = vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(() => (hidden ? 60 : 0))
  onTestFinished(() => { vi.unstubAllGlobals(); width.mockRestore(); rect.mockRestore(); text.mockRestore() })

  renderWithProviders(<ChatInput value="one short line" onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits />)
  const resized = () => act(() => { for (const o of observers) if (o.targets.some(isBox)) o.cb([], o.self) })
  const box = () => [screen.getByTestId('input-wrapper').getAttribute('data-inline-toolbar'), screen.getByTestId('sizer').dataset.height]
  resized()
  expect(box()).toEqual(['true', '46'])
  hidden = true
  resized()
  expect(box()).toEqual(['true', '46'])
})
