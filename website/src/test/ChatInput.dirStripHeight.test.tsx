import React from 'react'
import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'
import { registerComposerUpload, unregisterComposerUpload } from '../utils/composerSendHolds'
import { PREVIEW_STRIP_H, setStripHeight, stubStripHeights } from './stripHeights'

// The attachment preview strip now renders for folder references too, but the
// composer's manual-height compensation used to key off `pendingFiles` alone.
// With a manually resized composer and only a folder staged, the strip appeared
// without the FILE_PREVIEW_H allowance, so it ate into the textarea instead of
// expanding the wrapper.

const defaultProps = {
  value: '',
  onChange: vi.fn(),
  onSend: vi.fn(),
}

// The composer's own drag floor. The strip height is no longer a constant here:
// it is MEASURED off the rendered strip, which `stubStripHeights` gives a real
// box in jsdom. So these assertions read "drag floor + what the strip measured"
// rather than restating an arithmetic sum that lived in two files.
const INPUT_DRAG_MIN_H = 93
const MANUAL_H = 300

const outerOf = () => screen.getByLabelText('Message input').closest('.input-area') as HTMLElement

beforeEach(() => {
  vi.restoreAllMocks()
  stubStripHeights()
  localStorage.clear()
  // A persisted manual height is what activates the minHeight compensation.
  localStorage.setItem('mc-input-height', String(MANUAL_H))
})

describe('ChatInput preview-strip height compensation', () => {
  it('compensates for a dirs-only preview strip', () => {
    renderWithProviders(<ChatInput {...defaultProps} pendingDirs={['/repo/website/docs']} />)
    expect(outerOf().style.minHeight).toBe(`${INPUT_DRAG_MIN_H + PREVIEW_STRIP_H}px`)
  })

  it('compensates for a files-only preview strip (unchanged)', () => {
    renderWithProviders(<ChatInput {...defaultProps} pendingFiles={['/tmp/a.txt']} />)
    expect(outerOf().style.minHeight).toBe(`${INPUT_DRAG_MIN_H + PREVIEW_STRIP_H}px`)
  })

  // A measured height lands one commit AFTER the strip mounts, so the settling
  // 0 -> 81 must read as a BASELINE, not as "a strip just appeared". Without
  // that gate, opening a composer that already has something staged adds the
  // strip's height to the persisted manual height on every single mount, and it
  // compounds. Predicted constants never had this failure mode, so it is the
  // one measurement introduces and the one worth pinning.
  it('does not inflate the persisted height when a strip is present at mount', () => {
    renderWithProviders(<ChatInput {...defaultProps} pendingFiles={['/tmp/a.txt']} />)
    expect(outerOf().style.minHeight).toBe(`${INPUT_DRAG_MIN_H + PREVIEW_STRIP_H}px`)
    const wrapper = screen.getByTestId('input-wrapper')
    // The persisted height itself is untouched: only the floor moved.
    expect(wrapper.style.height).toBe(`${MANUAL_H}px`)
  })

  // An upload in flight is a tile in the attachment tray, so the tray is the
  // one box measured: with nothing staged the tray appears and the composer
  // grows by it; with a folder already staged the tray is already there and
  // the upload joins its row without moving anything.
  it('grows a pinned composer by the tray when an upload is the first attachment, and restores it', () => {
    localStorage.setItem('mc-input-height', String(INPUT_DRAG_MIN_H))
    const slot = 'strip-height-upload'
    const controller = new AbortController()
    onTestFinished(() => act(() => unregisterComposerUpload(slot, controller)))
    renderWithProviders(<ChatInput {...defaultProps} uploadSlot={slot} />)
    const wrapper = screen.getByTestId('input-wrapper')
    expect(wrapper.style.height).toBe(`${INPUT_DRAG_MIN_H}px`)

    act(() => registerComposerUpload(slot, controller, 'report.txt'))
    expect(screen.getByTestId('preview-strip')).toContainElement(screen.getByTestId('composer-upload-chip'))
    expect(wrapper.style.height).toBe(`${INPUT_DRAG_MIN_H + PREVIEW_STRIP_H}px`)
    expect(outerOf().style.minHeight).toBe(`${INPUT_DRAG_MIN_H + PREVIEW_STRIP_H}px`)

    act(() => setStripHeight('preview-strip', PREVIEW_STRIP_H + 10))
    expect(wrapper.style.height).toBe(`${INPUT_DRAG_MIN_H + PREVIEW_STRIP_H + 10}px`)

    act(() => unregisterComposerUpload(slot, controller))
    expect(screen.queryByTestId('preview-strip')).not.toBeInTheDocument()
    expect(wrapper.style.height).toBe(`${INPUT_DRAG_MIN_H}px`)
    expect(outerOf().style.minHeight).toBe(`${INPUT_DRAG_MIN_H}px`)
    expect(localStorage.getItem('mc-input-height')).toBe(String(INPUT_DRAG_MIN_H))
  })

  it('keeps the height when an upload joins a tray that is already showing', () => {
    const slot = 'strip-height-upload-joins'
    const controller = new AbortController()
    onTestFinished(() => act(() => unregisterComposerUpload(slot, controller)))
    renderWithProviders(<ChatInput {...defaultProps} uploadSlot={slot} pendingDirs={['/repo/website/docs']} />)
    const wrapper = screen.getByTestId('input-wrapper')
    expect(wrapper.style.height).toBe(`${MANUAL_H}px`)

    act(() => registerComposerUpload(slot, controller, 'report.txt'))
    expect(screen.getByTestId('preview-strip')).toContainElement(screen.getByTestId('composer-upload-chip'))
    expect(wrapper.style.height).toBe(`${MANUAL_H}px`)
    expect(outerOf().style.minHeight).toBe(`${INPUT_DRAG_MIN_H + PREVIEW_STRIP_H}px`)

    act(() => unregisterComposerUpload(slot, controller))
    expect(screen.queryByTestId('composer-upload-chip')).not.toBeInTheDocument()
    expect(wrapper.style.height).toBe(`${MANUAL_H}px`)
  })

  it('does not inflate the persisted height when an upload is already running at mount', () => {
    const slot = 'strip-height-mounted-upload'
    const controller = new AbortController()
    onTestFinished(() => act(() => unregisterComposerUpload(slot, controller)))
    registerComposerUpload(slot, controller, 'report.txt')
    renderWithProviders(<ChatInput {...defaultProps} uploadSlot={slot} />)
    expect(screen.getByTestId('composer-upload-strip')).toBeInTheDocument()
    expect(screen.getByTestId('input-wrapper').style.height).toBe(`${MANUAL_H}px`)
    expect(outerOf().style.minHeight).toBe(`${INPUT_DRAG_MIN_H + PREVIEW_STRIP_H}px`)
  })

  // A full batch stays one row of fixed-size tiles: the tray scrolls sideways
  // (with its edge cues) instead of growing, and every tile keeps its own
  // cancel, so each file can still be stopped.
  it('keeps a full upload batch in one scrolling row with a cancel on every tile', () => {
    const slot = 'strip-full-upload-batch'
    const controllers = Array.from({ length: 20 }, () => new AbortController())
    onTestFinished(() => act(() => {
      for (const controller of controllers) unregisterComposerUpload(slot, controller)
    }))
    controllers.forEach((controller, i) => registerComposerUpload(slot, controller, `long-phone-recording-${i}.mov`))
    renderWithProviders(<ChatInput {...defaultProps} uploadSlot={slot} />)
    const tray = screen.getByTestId('preview-strip')
    expect(tray).toHaveClass('overflow-x-auto')
    const chips = screen.getAllByTestId('composer-upload-chip')
    expect(chips).toHaveLength(20)
    // A phone can only reach an off-screen cancel by scrolling the row, so
    // each tile must keep its width (shrink-0, never squeezed past its cancel)
    // and its cancel must be visible at rest: no hover-only reveal, which a
    // touch screen never triggers.
    const hiddenAtRest = /(^|\s)(opacity-0|invisible|hidden)(\s|$)/
    for (const chip of chips) {
      expect(tray).toContainElement(chip)
      expect(chip).toHaveClass('shrink-0', 'h-16')
      const buttons = chip.querySelectorAll('button')
      expect(buttons).toHaveLength(1)
      const cancel = buttons[0]
      expect(cancel.getAttribute('aria-label')).toMatch(/^Cancel uploading /)
      for (let el: HTMLElement | null = cancel; el && el !== tray; el = el.parentElement) {
        expect(el.className).not.toMatch(hiddenAtRest)
      }
    }
    expect(outerOf().style.minHeight).toBe(`${INPUT_DRAG_MIN_H + PREVIEW_STRIP_H}px`)
  })

  // The terminal header sits inside the composer box, so a manually sized
  // composer must grow by it rather than squeeze the editor under the toolbar.
  it('grows a pinned composer by the terminal header and restores it', async () => {
    const TERMINAL_HEADER_H = 40
    const { rerender } = renderWithProviders(<ChatInput {...defaultProps} terminalCommands="local" />)
    const wrapper = screen.getByTestId('input-wrapper')
    expect(wrapper.style.height).toBe(`${MANUAL_H}px`)

    act(() => setStripHeight('composer-terminal-header', TERMINAL_HEADER_H))
    rerender(<ChatInput {...defaultProps} terminalCommands="local" value="! pwd" />)
    expect(screen.getByTestId('composer-terminal-header')).toBeInTheDocument()
    expect(wrapper.style.height).toBe(`${MANUAL_H + TERMINAL_HEADER_H}px`)
    expect(outerOf().style.minHeight).toBe(`${INPUT_DRAG_MIN_H + TERMINAL_HEADER_H}px`)

    rerender(<ChatInput {...defaultProps} terminalCommands="local" value="pwd" />)
    await waitFor(() => expect(screen.queryByTestId('composer-terminal-header')).not.toBeInTheDocument())
    expect(wrapper.style.height).toBe(`${MANUAL_H}px`)
    expect(outerOf().style.minHeight).toBe(`${INPUT_DRAG_MIN_H}px`)
    expect(localStorage.getItem('mc-input-height')).toBe(String(MANUAL_H))
  })

  it('does not compensate when nothing is staged', () => {
    renderWithProviders(<ChatInput {...defaultProps} />)
    expect(outerOf().style.minHeight).toBe(`${INPUT_DRAG_MIN_H}px`)
  })
})
