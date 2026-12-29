/**
 * The help tip (InfoTip) and the two full-screen viewers (the image Lightbox
 * and DiagramLightbox) answer Escape as overlay layers on the Escape stack
 * (issue #25202). Each used to claim Escape from its own window capture
 * listener. A later listener on the same window still ran after a claim, so
 * with two of them open one press closed both. On the stack the newest
 * overlay answers alone, and the next press reaches the one under it.
 *
 * Overlays are asked from window capture, ahead of every document listener,
 * so a tip or viewer opened inside a dialog closes before that dialog, even a
 * Radix dialog that answers Escape on document capture outside the stack.
 */
import { useState, type ReactNode } from 'react'
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import InfoTip, { HOVER_OPEN_DELAY_MS } from '../components/InfoTip'
import DiagramLightbox from '../components/DiagramLightbox'
import { Lightbox } from '../components/MarkdownRenderer'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '../components/ui/dialog'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'

/** A mermaid-shaped SVG, built through the DOM (see imageViewerEscapeIsolation). */
function diagramSvg(): string {
  const el = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  el.setAttribute('viewBox', '0 0 100 100')
  return el.outerHTML
}

const tips = () => screen.queryAllByRole('tooltip').map(t => t.textContent)
const glyphs = () => screen.getAllByRole('button', { name: 'More information' })

/** A mouse resting on the glyph past the open delay: the hover reveal, which
 *  holds while focus moves elsewhere (into a viewer). */
function hoverOpen(el: HTMLElement) {
  fireEvent.pointerEnter(el, { pointerType: 'mouse' })
  act(() => { vi.advanceTimersByTime(HOVER_OPEN_DELAY_MS + 1) })
}

function openImage() {
  act(() => {
    window.dispatchEvent(new CustomEvent('lightbox', { detail: { images: [{ src: 'a.png', alt: 'shot' }], index: 0 } }))
  })
  expect(screen.getByAltText('shot')).toBeInTheDocument()
}

/** A bubbling, cancelable Escape at the focused element, as a browser sends it. */
const press = () => act(() => {
  ;(document.activeElement ?? document.body).dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
})

/** A Radix dialog (ui/dialog) that closes on Escape from its own document
 *  capture listener, outside the stack. */
function RadixDialog({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState(true)
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent aria-label="host dialog">
        <DialogHeader><DialogTitle>Host</DialogTitle></DialogHeader>
        {children}
      </DialogContent>
    </Dialog>
  )
}

/** A dialog on the stack, as the update and onboarding dialogs register one. */
function StackDialog({ log }: { log: string[] }) {
  useEscapeLayer(true, () => { log.push('dialog') }, ESCAPE_PRIORITY.dialog)
  return null
}

describe('tips and viewers close one at a time, newest first', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks() })

  it('of two open tips, one Escape closes only the newer one', () => {
    render(<><InfoTip text="first" /><InfoTip text="second" /></>)
    const [a, b] = glyphs()
    hoverOpen(a)
    fireEvent.focus(b)
    expect(tips()).toEqual(['first', 'second'])
    press()
    expect(tips()).toEqual(['first'])
    press()
    expect(tips()).toEqual([])
  })

  it('an image viewer opened over an open tip closes first, then the tip', () => {
    render(<><InfoTip text="help" /><Lightbox /></>)
    hoverOpen(glyphs()[0])
    openImage()
    press()
    expect(screen.queryByAltText('shot')).not.toBeInTheDocument()
    expect(tips()).toEqual(['help'])
    press()
    expect(tips()).toEqual([])
  })

  it('a diagram viewer opened over an open tip closes first, then the tip', () => {
    const onClose = vi.fn()
    const { rerender } = render(<InfoTip text="help" />)
    hoverOpen(glyphs()[0])
    rerender(<><InfoTip text="help" /><DiagramLightbox svg={diagramSvg()} onClose={onClose} /></>)
    press()
    expect(onClose).toHaveBeenCalledTimes(1)
    expect(tips()).toEqual(['help'])
    rerender(<InfoTip text="help" />)
    press()
    expect(tips()).toEqual([])
  })
})

describe('the overlay pass', () => {
  function Layer({ log, name, priority, verdict }: { log: string[]; name: string; priority: number; verdict: 'take' | 'pass' | 'yield' }) {
    useEscapeLayer(true, () => { log.push(name); return verdict }, priority)
    return null
  }

  it('an overlay that yields leaves the press to its owner: no layer below is asked and nothing is claimed', () => {
    const log: string[] = []
    render(<><Layer log={log} name="dialog" priority={ESCAPE_PRIORITY.dialog} verdict="take" /><Layer log={log} name="viewer" priority={ESCAPE_PRIORITY.overlay} verdict="yield" /></>)
    const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    act(() => { document.body.dispatchEvent(esc) })
    expect(log).toEqual(['viewer'])
    expect(esc.defaultPrevented).toBe(false)
  })

  it('an overlay that passes hands the press on to the layers below', () => {
    const log: string[] = []
    render(<><Layer log={log} name="dialog" priority={ESCAPE_PRIORITY.dialog} verdict="take" /><Layer log={log} name="viewer" priority={ESCAPE_PRIORITY.overlay} verdict="pass" /></>)
    press()
    expect(log).toEqual(['viewer', 'dialog'])
  })
})

describe('a tip or viewer opened from a dialog closes before the dialog', () => {
  afterEach(() => { vi.restoreAllMocks() })

  it('a focused tip in a Radix dialog closes on the first Escape, the dialog on the next', () => {
    render(<RadixDialog><InfoTip text="field help" /></RadixDialog>)
    const glyph = glyphs()[0]
    act(() => { glyph.focus() })
    expect(tips()).toEqual(['field help'])
    press()
    expect(tips()).toEqual([])
    expect(screen.getByRole('dialog', { name: 'host dialog' })).toBeInTheDocument()
    press()
    expect(screen.queryByRole('dialog', { name: 'host dialog' })).not.toBeInTheDocument()
  })

  it('an image viewer opened from a Radix dialog closes first, the dialog on the next press', () => {
    render(<><RadixDialog><span>readme</span></RadixDialog><Lightbox /></>)
    openImage()
    press()
    expect(screen.queryByAltText('shot')).not.toBeInTheDocument()
    expect(screen.getByRole('dialog', { name: 'host dialog' })).toBeInTheDocument()
    press()
    expect(screen.queryByRole('dialog', { name: 'host dialog' })).not.toBeInTheDocument()
  })

  it('an image viewer opened from a dialog on the stack closes first, the dialog on the next press', () => {
    const log: string[] = []
    render(<><StackDialog log={log} /><Lightbox /></>)
    openImage()
    press()
    expect(screen.queryByAltText('shot')).not.toBeInTheDocument()
    expect(log).toEqual([])
    press()
    expect(log).toEqual(['dialog'])
  })

  it('a diagram viewer opened from a dialog on the stack closes first, the dialog on the next press', () => {
    const log: string[] = []
    const onClose = vi.fn()
    const { rerender } = render(<><StackDialog log={log} /><DiagramLightbox svg={diagramSvg()} onClose={onClose} /></>)
    press()
    expect(onClose).toHaveBeenCalledTimes(1)
    expect(log).toEqual([])
    rerender(<StackDialog log={log} />)
    press()
    expect(log).toEqual(['dialog'])
  })
})
