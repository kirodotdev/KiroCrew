import { describe, it, expect, vi, onTestFinished } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'
import { ComposerVoiceSliceOverride } from '../chat-core/composer/Composer'
import { SlotProvider } from '../providers/SlotContext'
import { addStashEntry, makeStashEntry } from '../utils/promptStash'
import { registerComposerUpload, unregisterComposerUpload } from '../utils/composerSendHolds'

/**
 * `inlineToolbarWhileFits` (#19608): the Crewmates DM composer is ONE row --
 * attach, text, mic, send on a single line -- while the draft fits that line,
 * and the ordinary two-row shape (toolbar under the text) once it does not or
 * once something other than text is staged. The shape is pinned on the inner
 * box as `data-inline-toolbar`, which the capture harness and these tests read.
 *
 * happy-dom lays nothing out: the fit probe measures a zero height against a
 * zero line height, so any draft WITHOUT a newline "fits". That is enough to
 * pin the rules that do not depend on layout -- the empty box, a newline, a
 * staged file, a quote, the default-off host -- while the wrap boundary itself
 * is the capture harness's (`capture-crew-composer-one-row.mjs`).
 */

/** A DM composer whose voice slice says it is recording (or not), with no
 *  dictation panel: the voice props reach ChatInput through the Composer
 *  root's slice, which the override stands in for. */
const recordingComposer = (recording: boolean) => (
  <ComposerVoiceSliceOverride inputProps={{ voiceRecording: recording, onVoiceToggle: vi.fn() }}>
    <ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits />
  </ComposerVoiceSliceOverride>
)

const wrapper = () => screen.getByTestId('input-wrapper')
const inline = () => wrapper().getAttribute('data-inline-toolbar') === 'true'

describe('ChatInput inlineToolbarWhileFits: the one-row shape', () => {
  it('is one row with an empty draft: the box is a row, the buttons are flex items of it', () => {
    renderWithProviders(<ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits onUploadFiles={vi.fn()} />)
    expect(inline()).toBe(true)
    expect(wrapper().className).toContain('flex items-center')
    // A finite pill radius (half the 46px box), not `rounded-full`: the
    // corner then eases to the two-row 16px instead of holding a 9999px
    // radius until the last frame of the transition.
    expect(wrapper().className).toContain('rounded-[23px]')
    expect(wrapper().className).not.toContain('rounded-full')
    // The bottom row dissolves (`contents`) so its two clusters sit on the
    // text's line, the attach cluster first and the send cluster last.
    const row = screen.getByTestId('composer-bottom-row')
    expect(row.className).toBe('contents')
    expect(row.firstElementChild!.className).toContain('order-first')
    expect(row.lastElementChild!.className).toContain('order-last')
    // The same three controls as the two-row shape: attach, and send (disabled
    // on an empty draft, as always).
    expect(screen.getByRole('button', { name: /attach files|add files/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled()
  })

  it('stays one row on a short draft, with Send live on the single line', () => {
    renderWithProviders(<ChatInput value="ship it" onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits />)
    expect(inline()).toBe(true)
    expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled()
  })

  it.each([['one row', 'ship it', 23], ['two rows', 'first\nsecond', 16]])('rounds a notice row to the composer radius minus the gap in the %s shape', (_shape, value, radius) => {
    renderWithProviders(<ChatInput value={value} onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits prefillHint />)
    const dock = screen.getByTestId('composer-dock')
    expect(dock.style.borderRadius).toBe(`${radius}px`)
    expect(dock.style.getPropertyValue('--composer-notice-radius')).toBe(`${radius - 6}px`)
    // m-1.5 is that 6px gap.
    expect(dock.querySelector('[data-composer-notice]')).toHaveClass('m-1.5', 'rounded-[var(--composer-notice-radius)]')
  })

  it('opens to two rows on a newline: a second line never fits one row, whatever the width', () => {
    renderWithProviders(<ChatInput value={'first\nsecond'} onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits />)
    expect(inline()).toBe(false)
    expect(wrapper().className).toContain('rounded-2xl')
    expect(screen.getByTestId('composer-bottom-row').className).toContain('justify-between')
  })

  it('keeps one row through focus and blur on a list draft, with the list-indent hint screen-reader only', () => {
    renderWithProviders(<ChatInput value="- item" onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits />)
    const ta = screen.getByRole('textbox')
    expect(inline()).toBe(true)
    expect(screen.getByTestId('list-indent-hint').className).toBe('sr-only')
    fireEvent.focus(ta)
    // Focus does not reshape the box: the hint stays out of the visual row
    // and is still described to screen readers.
    expect(inline()).toBe(true)
    expect(screen.getByTestId('list-indent-hint').className).toBe('sr-only')
    expect(ta.getAttribute('aria-describedby')).toContain(screen.getByTestId('list-indent-hint').id)
    fireEvent.blur(ta)
    expect(inline()).toBe(true)
  })

  it('keeps the list-indent hint screen-reader only once the draft no longer fits one row', () => {
    renderWithProviders(<ChatInput value={'- item\n- next'} onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits />)
    const ta = screen.getByRole('textbox')
    fireEvent.focus(ta)
    expect(inline()).toBe(false)
    expect(screen.getByTestId('list-indent-hint').className).toBe('sr-only')
  })

  it('opens to two rows while a file is staged: the file strip has no place on one line', () => {
    renderWithProviders(<ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits pendingFiles={['a.txt']} onRemoveFile={vi.fn()} />)
    expect(inline()).toBe(false)
  })

  // A staged folder (`@src/` in the draft) draws the same strip as a file.
  it('opens to two rows while a folder is staged', () => {
    renderWithProviders(<ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits pendingDirs={['src/']} onRemoveDir={vi.fn()} />)
    expect(inline()).toBe(false)
  })

  // An upload in flight draws the send-held line under a draft; on the single
  // row it would sit beside the text and squeeze it.
  it('opens to two rows while a draft waits on an upload', () => {
    renderWithProviders(<ChatInput value="see attached" onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits holdSend uploading onUploadFiles={vi.fn()} />)
    expect(screen.getByTestId('composer-send-held')).toBeInTheDocument()
    expect(inline()).toBe(false)
  })

  // The running uploads' chips draw even with an empty draft (no send-held
  // line then); on the single row they would squeeze the text to nothing.
  it('opens to two rows while an upload runs with an empty draft, and returns once it ends', () => {
    const controller = new AbortController()
    onTestFinished(() => { unregisterComposerUpload('chat-up', controller) })
    renderWithProviders(<ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits uploadSlot="chat-up" onUploadFiles={vi.fn()} />)
    expect(inline()).toBe(true)
    act(() => registerComposerUpload('chat-up', controller, 'a.png'))
    expect(screen.getByTestId('composer-upload-chip')).toBeInTheDocument()
    expect(inline()).toBe(false)
    act(() => unregisterComposerUpload('chat-up', controller))
    expect(screen.queryByTestId('composer-upload-chip')).toBeNull()
    expect(inline()).toBe(true)
  })

  // Without the dictation panel (setting off, or reduced motion) a
  // recording draws the voice bar's Recording strip; on the single row it would
  // sit beside the text and squeeze both.
  it('opens to two rows while recording draws the Recording strip', () => {
    renderWithProviders(recordingComposer(true))
    expect(screen.getByText('Recording')).toBeInTheDocument()
    expect(inline()).toBe(false)
  })

  it('returns to one row once the recording ends', () => {
    const { rerender } = renderWithProviders(recordingComposer(true))
    expect(inline()).toBe(false)
    rerender(recordingComposer(false))
    expect(screen.queryByText('Recording')).toBeNull()
    expect(inline()).toBe(true)
  })

  it('opens to two rows while a quote is staged', () => {
    renderWithProviders(
      <ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits pendingQuote={{ text: 'quoted', role: 'assistant' }} onRemoveQuote={vi.fn()} />,
    )
    expect(inline()).toBe(false)
  })

  // The prompt stash's status line (here, a stashed count) is a strip like
  // the send-held notice: on the single row it would squeeze the text.
  it('opens to two rows while the prompt stash shows its status line', () => {
    localStorage.clear()
    expect(addStashEntry('chat-1', makeStashEntry('saved draft', []))).toBe(true)
    renderWithProviders(
      <SlotProvider slotId="chat-1"><ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits /></SlotProvider>,
    )
    expect(inline()).toBe(false)
    localStorage.clear()
  })

  it('mounts the fit probe only for an opted-in host, hidden and out of the accessibility tree', () => {
    renderWithProviders(<ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits />)
    const probe = screen.getByTestId('composer-one-row-probe')
    expect(probe.getAttribute('aria-hidden')).toBe('true')
    expect(probe.className).toContain('invisible')
    expect(probe.className).toContain('pointer-events-none')
    // The touch font floor (16px, keyed on this attribute) must reach the
    // probe too, or it measures at 14px while the textarea wraps at 16px.
    expect(probe.hasAttribute('data-composer-typo')).toBe(true)
  })

  // The probe holds the whole draft. A long one (Quote on a long reply)
  // wrapped it a thousand pixels tall inside the box, so revealing the caret
  // scrolled the box itself and left it blank. Zero height keeps it out of
  // the box's scrollable area; the fit is read from `scrollHeight`, which
  // still reports the wrapped height. The real-layout half is the
  // `capture-bot-chat-long-quote.mjs` harness.
  it('gives the fit probe no height of its own, so a long draft cannot scroll the box', () => {
    renderWithProviders(<ChatInput value={'word '.repeat(400)} onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits />)
    const probe = screen.getByTestId('composer-one-row-probe')
    expect(probe.className.split(/\s+/)).toContain('h-0')
    expect(probe.className).toContain('overflow-y-auto')
    expect(probe.className).toContain('absolute')
  })

  // One row centres the text line on the buttons: equal padding above and
  // below, set on the text column so the textarea, its paste mirror and the
  // Lexical editor all read it. Two rows keep INPUT_TYPO's 12px over 4px.
  it('centres the text line on the single row, and only there', () => {
    renderWithProviders(<ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits />)
    const column = () => screen.getByRole('textbox').parentElement!
    expect(column().className).toContain('[--composer-pt:max(0px,calc((44px_-_1.5em)_/_2))]')
    expect(column().className).toContain('[--composer-pb:max(0px,calc((44px_-_1.5em)_/_2))]')
    expect(screen.getByRole('textbox').className).toContain('pt-[var(--composer-pt,0.75rem)]')
  })

  it('keeps the two-row text padding once the box opens', () => {
    renderWithProviders(<ChatInput value={'first\nsecond'} onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits />)
    expect(screen.getByRole('textbox').parentElement!.className).not.toContain('--composer-pt')
  })

  // The ordinary composer draws session chrome in its toolbar and keeps two
  // rows: a host that does not opt in is untouched -- no shape attribute, no
  // probe, the bottom row as it was.
  it('is off by default: the ordinary composer keeps its two rows and mounts no probe', () => {
    renderWithProviders(<ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} />)
    expect(wrapper().hasAttribute('data-inline-toolbar')).toBe(false)
    expect(wrapper().className).toContain('rounded-2xl')
    expect(wrapper().className).not.toContain('rounded-full')
    expect(screen.queryByTestId('composer-one-row-probe')).toBeNull()
    expect(screen.getByTestId('composer-bottom-row').className).toContain('justify-between')
    // No sizer either: the box's parent is the same element it was before.
    expect(screen.queryByTestId('composer-sizer')).toBeNull()
    expect(wrapper().className).not.toContain('shrink-0')
  })

  // The sizer around the box is what animates the change of shape; it wears
  // the same corner the box does so the clip during the slide is rounded too.
  // It clips with `overflow: clip`, not `hidden`: a `hidden` box can still be
  // scrolled, and while the sizer is shorter than the box it has just grown,
  // the caret sits in the clipped top band. WebKit then scrolls the sizer to
  // bring the caret into view (-8px, -26px, back to 0: a visible jump at the
  // one-row -> two-row wrap). A `clip` box has no scroll position to move.
  it('wraps the box in a bottom-aligned sizer that shares its corner and cannot be scrolled', () => {
    renderWithProviders(<ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits />)
    const sizer = screen.getByTestId('composer-sizer')
    expect(sizer.contains(wrapper())).toBe(true)
    expect(sizer.className).toContain('justify-end')
    expect(sizer.className).toContain('rounded-[23px]')
    expect(sizer.className).toContain('overflow-clip')
    expect(sizer.className).not.toContain('overflow-hidden')
    // The inner box must not shrink to a pinned sizer, or its measure never moves.
    expect(wrapper().className).toContain('shrink-0')
  })
})

// The one-row -> two-row flip changes the textarea's WIDTH (the single row's
// column becomes the full box), so the autosize width observer re-measures the
// height. Writing that height inside the observer's own callback resizes the
// element it watches, so the engine owes it a second delivery in the same
// frame: WebKit logs "ResizeObserver loop completed with undelivered
// notifications" on every flip. The write belongs on the next frame.
describe('ChatInput inlineToolbarWhileFits: the width observer at the shape flip', () => {
  it('writes the textarea height on the frame after a width change, never inside the observer callback', () => {
    const observers: { cb: ResizeObserverCallback; targets: Element[]; self: ResizeObserver }[] = []
    vi.stubGlobal('ResizeObserver', class {
      private targets: Element[] = []
      constructor(cb: ResizeObserverCallback) { observers.push({ cb, targets: this.targets, self: this as unknown as ResizeObserver }) }
      observe(target: Element) { this.targets.push(target) }
      unobserve() {}
      disconnect() {}
    })
    onTestFinished(() => { vi.unstubAllGlobals() })
    // Frames run only when the test says so, so "inside the callback" and
    // "on the next frame" are two separate, observable moments.
    const frames: FrameRequestCallback[] = []
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => { frames.push(cb); return frames.length })
    onTestFinished(() => raf.mockRestore())
    // The off-screen measuring twin reports this content height.
    let contentHeight = 0
    const scrollHeight = vi.spyOn(HTMLTextAreaElement.prototype, 'scrollHeight', 'get').mockImplementation(() => contentHeight)
    onTestFinished(() => scrollHeight.mockRestore())

    renderWithProviders(<ChatInput value="a draft that is about to wrap" onChange={vi.fn()} onSend={vi.fn()} inlineToolbarWhileFits />)
    const ta = screen.getByRole('textbox') as HTMLTextAreaElement
    // The first measurement after mount runs on the next frame.
    act(() => { for (const frame of frames.splice(0)) frame(0) })
    expect(ta.style.height).toBe('44px')
    const watchers = observers.filter(o => o.targets.includes(ta))
    expect(watchers.length).toBeGreaterThan(0)

    // The flip: the column widens and the draft now needs a taller box.
    let width = 0
    Object.defineProperty(ta, 'clientWidth', { configurable: true, get: () => width })
    width = 320
    contentHeight = 68
    frames.splice(0)
    for (const o of watchers) o.cb([{ target: ta } as unknown as ResizeObserverEntry], o.self)
    expect(ta.style.height).toBe('44px')

    for (const frame of frames.splice(0)) frame(0)
    expect(ta.style.height).toBe('68px')
  })
})
