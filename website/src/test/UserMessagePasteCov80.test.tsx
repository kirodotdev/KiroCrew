/**
 * UserMessage — the paste-chip paths the main UserMessage suite leaves cold.
 *
 * A sent bubble renders a large paste as a chip ("[ Paste #1 · 4 lines ]"), so
 * every route OUT of the bubble has to re-expand it: the copy button, the edit
 * draft, and a native select+copy (the onCopy interceptor, which clones the
 * selected DOM and swaps each `[data-paste-seq]` chip for its original text).
 * The interceptor also has four bail-outs that must leave the browser's own
 * copy alone. Plus the pin affordance, which is pure prop plumbing.
 */
import type { ReactNode } from 'react'
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import UserMessage from '../pages/chat/UserMessage'
import { expandAll, type PasteBlock } from '../utils/pasteTokens'
import { renderUserContent } from '../pages/chat/ChatPageMessageContent'
import { FENCED_PYTHON } from './codePasteSamples'
import { i18nT } from '../i18n/t'

vi.mock('../utils/clipboard', () => ({ copyToClipboard: vi.fn().mockResolvedValue(undefined) }))
vi.mock('../utils/shareUrl', () => ({ copySessionLink: vi.fn().mockResolvedValue(undefined) }))

import { copyToClipboard } from '../utils/clipboard'

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { act(() => { vi.runAllTimers() }); vi.useRealTimers(); vi.clearAllMocks() })

const BLOCK: PasteBlock = { id: 'p1', seq: 1, lines: 4, content: 'zzq-line-1\nzzq-line-2\nzzq-line-3\nzzq-line-4' }
const TOKEN = '[ Paste #1 · 4 lines ]'

/** Stand-in for the real renderer: emits the chip as the markdown renderer
 *  does, i.e. a span carrying data-paste-seq. */
const renderWithChip = (content: string) => (
  <span data-testid="content">
    {content.split(TOKEN).flatMap((part, i) => (
      i === 0
        ? [<span key={`t${i}`}>{part}</span>]
        : [<span key={`c${i}`} data-paste-seq="1">{TOKEN}</span>, <span key={`t${i}`}>{part}</span>]
    ))}
  </span>
)

/** Select the whole bubble and fire a copy event whose clipboardData is
 *  observable (happy-dom's ClipboardEvent init does not accept one). */
function copyFrom(bubble: HTMLElement, opts: { collapse?: boolean; outside?: HTMLElement } = {}) {
  const setData = vi.fn()
  const range = document.createRange()
  range.selectNodeContents(opts.outside ?? bubble)
  if (opts.collapse) range.collapse(true)
  const sel = window.getSelection()!
  sel.removeAllRanges()
  sel.addRange(range)

  const ev = new Event('copy', { bubbles: true, cancelable: true })
  Object.defineProperty(ev, 'clipboardData', { value: { setData } })
  bubble.dispatchEvent(ev)
  return { setData, defaultPrevented: ev.defaultPrevented }
}

const bubbleOf = (container: HTMLElement) => container.querySelector('.msg-content') as HTMLElement

describe('UserMessage paste chips', () => {
  it('copies the EXPANDED text, not the chip label', async () => {
    render(<UserMessage content={`before ${TOKEN} after`} meta={{ pastes: [BLOCK] }} renderContent={renderWithChip} />)
    // The copy resolves a promise before it flashes the outcome state. Run the
    // click inside an async act so that update lands in the act scope.
    await act(async () => { fireEvent.click(screen.getByTitle(i18nT('pages.chat.userMessage.copy'))) })
    expect(copyToClipboard).toHaveBeenCalledWith(`before ${BLOCK.content} after`)
  })

  it('opens the editor on the EXPANDED text so the pasted body is editable', () => {
    render(
      <UserMessage
        content={`head ${TOKEN}`}
        meta={{ pastes: [BLOCK] }}
        renderContent={renderWithChip}
        canEdit
        onEditResend={() => {}}
      />,
    )
    fireEvent.click(screen.getByTitle(i18nT('pages.chat.userMessage.edit_resend')))
    expect(screen.getByRole('textbox')).toHaveValue(`head ${BLOCK.content}`)
  })

  // ⌘↑ / Ctrl+Up edit request (#11402): ChatPage raises a sequence number; the
  // rising edge opens the same editor the hover affordance drives.
  it('opens the editor on a rising editRequest edge (#11402)', () => {
    const { rerender } = render(
      <UserMessage content="editable text" renderContent={renderWithChip} canEdit onEditResend={() => {}} editRequest={0} />,
    )
    expect(screen.queryByRole('textbox')).toBeNull()
    rerender(
      <UserMessage content="editable text" renderContent={renderWithChip} canEdit onEditResend={() => {}} editRequest={1} />,
    )
    expect(screen.getByRole('textbox')).toHaveValue('editable text')
  })

  it('ignores the edit request without edit eligibility (canEdit false)', () => {
    const { rerender } = render(
      <UserMessage content="locked text" renderContent={renderWithChip} onEditResend={() => {}} editRequest={0} />,
    )
    rerender(
      <UserMessage content="locked text" renderContent={renderWithChip} onEditResend={() => {}} editRequest={1} />,
    )
    expect(screen.queryByRole('textbox')).toBeNull()
  })

  it('does not re-open the editor when the same sequence re-renders', () => {
    const { rerender } = render(
      <UserMessage content="steady text" renderContent={renderWithChip} canEdit onEditResend={() => {}} editRequest={1} />,
    )
    expect(screen.getByRole('textbox')).toBeInTheDocument()
    // Cancel (Escape path) — the editor closes; a re-render with the SAME seq
    // must not re-open it over the user's dismissed draft.
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Escape' })
    expect(screen.queryByRole('textbox')).toBeNull()
    rerender(
      <UserMessage content="steady text" renderContent={renderWithChip} canEdit onEditResend={() => {}} editRequest={1} />,
    )
    expect(screen.queryByRole('textbox')).toBeNull()
  })

  it('acknowledges a consumed request exactly once so the caller can drop it', () => {
    const onEditConsumed = vi.fn()
    const { rerender } = render(
      <UserMessage content="ack text" renderContent={renderWithChip} canEdit onEditResend={() => {}} editRequest={1} onEditConsumed={onEditConsumed} />,
    )
    expect(onEditConsumed).toHaveBeenCalledTimes(1)
    rerender(
      <UserMessage content="ack text" renderContent={renderWithChip} canEdit onEditResend={() => {}} editRequest={1} onEditConsumed={onEditConsumed} />,
    )
    expect(onEditConsumed).toHaveBeenCalledTimes(1)
  })

  it('does not clobber an in-progress draft on a second rising edge (GPT 5.6 review)', () => {
    const { rerender } = render(
      <UserMessage content="original text" renderContent={renderWithChip} canEdit onEditResend={() => {}} editRequest={1} />,
    )
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'unsaved edit' } })
    expect(screen.getByRole('textbox')).toHaveValue('unsaved edit')
    // A second ⌘↑/Ctrl+↑ press while this row is still open editing must not
    // restart the editor from `content` and silently drop the typed text.
    rerender(
      <UserMessage content="original text" renderContent={renderWithChip} canEdit onEditResend={() => {}} editRequest={2} />,
    )
    expect(screen.getByRole('textbox')).toHaveValue('unsaved edit')
  })

  it('never acknowledges an ineligible request (nothing consumed, nothing to drop)', () => {
    const onEditConsumed = vi.fn()
    const { rerender } = render(
      <UserMessage content="locked ack" renderContent={renderWithChip} onEditResend={() => {}} editRequest={1} onEditConsumed={onEditConsumed} />,
    )
    rerender(
      <UserMessage content="locked ack" renderContent={renderWithChip} onEditResend={() => {}} editRequest={2} onEditConsumed={onEditConsumed} />,
    )
    expect(onEditConsumed).not.toHaveBeenCalled()
  })

  it('rewrites a selection copy so the chip becomes its original content', () => {
    const { container } = render(
      <UserMessage content={`head ${TOKEN} tail`} meta={{ pastes: [BLOCK] }} renderContent={renderWithChip} />,
    )
    const { setData, defaultPrevented } = copyFrom(bubbleOf(container))

    expect(setData).toHaveBeenCalledTimes(1)
    const written = setData.mock.calls[0][1] as string
    expect(written).toContain(BLOCK.content)
    expect(written).not.toContain('Paste #1')
    expect(defaultPrevented).toBe(true)
  })

  it('leaves a chip with no matching paste block untouched', () => {
    const { container } = render(
      <UserMessage
        content={`head ${TOKEN} tail`}
        meta={{ pastes: [{ ...BLOCK, seq: 9 }] }}
        renderContent={renderWithChip}
      />,
    )
    const { setData } = copyFrom(bubbleOf(container))
    expect(setData.mock.calls[0][1]).toContain('Paste #1')
  })

  it('does not intercept the copy when the message has no pastes', () => {
    const { container } = render(<UserMessage content="plain zzq" renderContent={renderWithChip} />)
    const { setData, defaultPrevented } = copyFrom(bubbleOf(container))
    expect(setData).not.toHaveBeenCalled()
    expect(defaultPrevented).toBe(false)
  })

  it('does not intercept a collapsed selection', () => {
    const { container } = render(
      <UserMessage content={`head ${TOKEN}`} meta={{ pastes: [BLOCK] }} renderContent={renderWithChip} />,
    )
    const { setData } = copyFrom(bubbleOf(container), { collapse: true })
    expect(setData).not.toHaveBeenCalled()
  })

  it('does not intercept a selection that lies outside the bubble', () => {
    const outside = document.createElement('div')
    outside.textContent = 'zzq-outside'
    document.body.appendChild(outside)
    const { container } = render(
      <UserMessage content={`head ${TOKEN}`} meta={{ pastes: [BLOCK] }} renderContent={renderWithChip} />,
    )
    const { setData } = copyFrom(bubbleOf(container), { outside })
    expect(setData).not.toHaveBeenCalled()
    outside.remove()
  })

  it('does not intercept when the selection carries no chip', () => {
    const { container } = render(
      <UserMessage content="no chip here" meta={{ pastes: [BLOCK] }} renderContent={renderWithChip} />,
    )
    const { setData } = copyFrom(bubbleOf(container))
    expect(setData).not.toHaveBeenCalled()
  })
})

describe('UserMessage copy, fenced paste chips', () => {
  const FENCED: PasteBlock = { id: 'f1', seq: 1, lines: 14, content: FENCED_PYTHON }
  const PROSE: PasteBlock = { ...BLOCK }
  const copied = (content: string, pastes: PasteBlock[], renderContent: (c: string, m?: Record<string, unknown>) => ReactNode) => {
    const { container } = render(<UserMessage content={content} meta={{ pastes }} renderContent={renderContent} />)
    return copyFrom(bubbleOf(container)).setData.mock.calls.at(-1)?.[1] as string
  }
  const realRenderer = (c: string, m?: Record<string, unknown>) => renderUserContent({ content: c, meta: m })

  it.each([
    ['after text', `Why?${TOKEN}`],
    ['between text', `see ${TOKEN} please`],
  ])('copies a bubble with a fenced chip %s as the wire text', (_case, content) => {
    const text = copied(content, [FENCED], renderWithChip)
    expect(text).toBe(expandAll(content, [FENCED]))
    expect(text).toContain(`\n${FENCED_PYTHON}`)
  })

  it('copies a history row with a fenced chip as the text it was sent as', () => {
    const wire = expandAll(`see ${TOKEN} please`, [FENCED])
    expect(copied(wire, [FENCED], realRenderer)).toBe(wire)
  })

  it('copies a prose chip between text unchanged', () => {
    expect(copied(`see ${TOKEN} please`, [PROSE], renderWithChip)).toBe(`see ${PROSE.content} please`)
  })
})

/**
 * Visually-hidden text must not reach the clipboard.
 *
 * A file or folder chip in a sent bubble names its full path twice: the short
 * label on screen (`aria-hidden`, so a reader is not told it twice) and the
 * whole path as `sr-only` text, which a reader announces and a sighted user
 * never sees. `user-select: none` keeps that hidden text out of the browser's
 * own copy, but this handler does not go through the browser: it serializes a
 * cloned range with `textContent`, which consults no CSS at all. So the
 * interceptor has to drop the hidden nodes itself, and only inside its own
 * gate — `meta.pastes` non-empty AND a chip in the selection — is that gate
 * even reached, which is why an ordinary message copies correctly regardless.
 *
 * The pair of directions matters as much as the leak: strip by `sr-only` and
 * the label survives; strip by `aria-hidden` and the clipboard loses the only
 * text the user can see.
 */
const HIDDEN_PATH = '/home/u/q3/report.pdf'

/** A bubble holding a paste chip AND an inert path chip of the shape the real
 *  renderer emits: visible label muted for a reader, whole path hidden from
 *  the screen. `extra` adds hidden text that is NOT inside a chip. */
const renderWithChipAndPath = (extra?: string) => (content: string) => (
  <span data-testid="content">
    {content.split(TOKEN).flatMap((part, i) => (
      i === 0
        ? [<span key={`t${i}`}>{part}</span>]
        : [<span key={`c${i}`} data-paste-seq="1">{TOKEN}</span>, <span key={`t${i}`}>{part}</span>]
    ))}
    <span title={HIDDEN_PATH}>
      <span aria-hidden="true">@report.pdf</span>
      <span className="sr-only select-none">{HIDDEN_PATH}</span>
    </span>
    {extra ? <span className="sr-only">{extra}</span> : null}
  </span>
)

describe('UserMessage copy, visually-hidden text', () => {
  it('keeps a chip screen-reader path out of the copied text', () => {
    const { container } = render(
      <UserMessage content={`head ${TOKEN}`} meta={{ pastes: [BLOCK] }} renderContent={renderWithChipAndPath()} />,
    )
    const { setData } = copyFrom(bubbleOf(container))

    expect(setData).toHaveBeenCalledTimes(1)
    expect(setData.mock.calls[0][1] as string).not.toContain(HIDDEN_PATH)
  })

  it('keeps the visible label, which is hidden from a reader rather than from the screen', () => {
    const { container } = render(
      <UserMessage content={`head ${TOKEN}`} meta={{ pastes: [BLOCK] }} renderContent={renderWithChipAndPath()} />,
    )
    const { setData } = copyFrom(bubbleOf(container))

    const written = setData.mock.calls[0][1] as string
    expect(written).toContain('@report.pdf')
    // The chip is dropped for its hidden half only: the paste this handler
    // exists to expand still expands.
    expect(written).toContain(BLOCK.content)
  })

  it('drops visually-hidden text anywhere in the bubble, not only inside a chip', () => {
    const { container } = render(
      <UserMessage
        content={`head ${TOKEN}`}
        meta={{ pastes: [BLOCK] }}
        renderContent={renderWithChipAndPath('zzq-announcement')}
      />,
    )
    const { setData } = copyFrom(bubbleOf(container))

    expect(setData.mock.calls[0][1] as string).not.toContain('zzq-announcement')
  })
})

/**
 * Copying the bubble's LAST line by multi-click (#7891).
 *
 * A double/triple-click of the last line normalizes to a boundary point just
 * PAST the bubble — the selection's end lives in the bubble's parent — which
 * hoists `range.commonAncestorContainer` above the bubble. The interceptor's
 * ancestor-containment early-return then bailed, and the browser's own copy
 * shipped the literal chip label ("[ Paste #1 - 4 lines ]") that this handler
 * exists to replace. happy-dom performs no native multi-click selection, so the
 * normalized geometry is modelled directly, as PR #7875 does for the toolbar.
 */
function copyFromNormalized(bubble: HTMLElement, opts: { endAfter?: HTMLElement } = {}) {
  const setData = vi.fn()
  const parent = bubble.parentElement!
  const childIndex = (node: Node) => Array.from(parent.childNodes).indexOf(node as ChildNode)
  const range = document.createRange()
  // Normalization moves only the far boundary: the near one stays inside the
  // bubble, which is what keeps this distinguishable from a foreign selection.
  range.setStart(bubble, 0)
  range.setEnd(parent, childIndex(opts.endAfter ?? bubble) + 1)

  const sel = window.getSelection()!
  sel.removeAllRanges()
  sel.addRange(range)

  const ev = new Event('copy', { bubbles: true, cancelable: true })
  Object.defineProperty(ev, 'clipboardData', { value: { setData } })
  bubble.dispatchEvent(ev)
  return { setData, defaultPrevented: ev.defaultPrevented }
}

describe('UserMessage paste chips, multi-click on the last line', () => {
  it('still expands the chip when the selection end is normalized past the bubble', () => {
    const { container } = render(
      <UserMessage content={`head ${TOKEN}`} meta={{ pastes: [BLOCK] }} renderContent={renderWithChip} />,
    )
    const bubble = bubbleOf(container)
    const { setData, defaultPrevented } = copyFromNormalized(bubble)

    expect(setData).toHaveBeenCalledWith('text/plain', `head ${BLOCK.content}`)
    expect(defaultPrevented).toBe(true)
  })

  it('keeps ignoring a selection that genuinely runs past the bubble into a sibling', () => {
    const { container } = render(
      <UserMessage content={`head ${TOKEN}`} meta={{ pastes: [BLOCK] }} renderContent={renderWithChip} />,
    )
    const bubble = bubbleOf(container)
    // A real neighbour after the bubble, so the overhang holds text rather than
    // just the bubble's closing boundary. Accepting this would rewrite a
    // clipboard payload that reaches beyond the message the handler owns.
    const neighbour = document.createElement('div')
    neighbour.textContent = 'zzq-neighbour'
    bubble.parentElement!.appendChild(neighbour)

    const { setData } = copyFromNormalized(bubble, { endAfter: neighbour })
    expect(setData).not.toHaveBeenCalled()
    neighbour.remove()
  })
})

describe('UserMessage pin affordance', () => {
  it('offers Pin for an unpinned message and calls back on click', () => {
    const onTogglePin = vi.fn()
    render(
      <UserMessage
        content="zzq"
        messageTs="zzq-ts"
        renderContent={(c: string) => <span>{c}</span>}
        onTogglePin={onTogglePin}
      />,
    )
    fireEvent.click(screen.getByTitle(i18nT('pages.chat.userMessage.pin_message')))
    expect(onTogglePin).toHaveBeenCalledTimes(1)
  })

  it('offers Unpin for a pinned message', () => {
    render(
      <UserMessage
        content="zzq"
        messageTs="zzq-ts"
        pinned
        renderContent={(c: string) => <span>{c}</span>}
        onTogglePin={() => {}}
      />,
    )
    expect(screen.getByTitle(i18nT('pages.chat.userMessage.unpin_message'))).toBeInTheDocument()
  })

  it('hides the pin affordance without a message timestamp', () => {
    render(<UserMessage content="zzq" renderContent={(c: string) => <span>{c}</span>} onTogglePin={() => {}} />)
    expect(screen.queryByTitle(i18nT('pages.chat.userMessage.pin_message'))).not.toBeInTheDocument()
  })
})
