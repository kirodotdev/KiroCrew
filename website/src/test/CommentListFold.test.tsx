import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { CommentList, instructionDraftKeyFor, REVEAL_COMMENT_ROW_EVENT, type InlineComment } from '../components/CommentOverlay'
import { scrollMemoryKeyFor } from '../hooks/useScrollMemory'
import '../i18n'

// #58287: the side panel's pending comments box folds to its header row (the
// count, the instruction toggle and Submit All) so a long review leaves room
// for the document, and opens again with one click on the count.

const COMMENTS: InlineComment[] = [
  { id: 'c1', anchor: 'first paragraph', text: 'tighten this' },
  { id: 'c2', anchor: 'second paragraph', text: 'add a citation' },
]
const PATH = '/workspace/project/README.md'
const keyIn = (slot: string) => instructionDraftKeyFor(scrollMemoryKeyFor(slot, 'file:1'), PATH)

afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks() })

function list(draftKey?: string, onSubmitAll: (note?: string) => unknown = vi.fn()) {
  return <CommentList comments={COMMENTS} onEdit={vi.fn()} onRemove={vi.fn()} onSubmitAll={onSubmitAll as never} enableExtraPrompt draftKey={draftKey} />
}

const toggle = () => screen.getByRole('button', { name: '2 comments pending' })
const region = () => document.getElementById(toggle().getAttribute('aria-controls')!)!
/** The fold itself: `FolderBody`'s outer box, inert and hidden from assistive technology while closed. */
const fold = () => region().firstElementChild as HTMLElement

describe('CommentList fold', () => {
  it('starts open, and the count is a disclosure button that controls the rows', () => {
    render(list())
    expect(toggle()).toHaveAttribute('aria-expanded', 'true')
    expect(region()).toContainElement(document.querySelector('[data-comment-id="c1"]') as HTMLElement)
    expect(fold()).toHaveAttribute('aria-hidden', 'false')
    expect(fold()).not.toHaveAttribute('inert')
  })

  it('folds to the header row and opens again with one click', () => {
    render(list())
    fireEvent.click(toggle())
    expect(toggle()).toHaveAttribute('aria-expanded', 'false')
    expect(fold()).toHaveAttribute('aria-hidden', 'true')
    expect(fold()).toHaveAttribute('inert')
    expect(screen.getByText(/Submit All/).closest('button')).toBeVisible()
    fireEvent.click(toggle())
    expect(toggle()).toHaveAttribute('aria-expanded', 'true')
    expect(fold()).not.toHaveAttribute('inert')
  })

  it('keeps Submit All working while folded, with the typed instruction', () => {
    const onSubmitAll = vi.fn()
    render(list(undefined, onSubmitAll))
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    fireEvent.change(screen.getByLabelText('Overall instruction'), { target: { value: 'keep it short' } })
    fireEvent.click(toggle())
    fireEvent.click(screen.getByText(/Submit All/))
    expect(onSubmitAll).toHaveBeenCalledWith('keep it short')
  })

  it('opens when the instruction toggle is turned on while folded', () => {
    render(list())
    fireEvent.click(toggle())
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    expect(toggle()).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByLabelText('Overall instruction')).toHaveFocus()
  })

  it('remembers the fold per panel, and not for another chat', () => {
    const first = render(list(keyIn('fold-a')))
    fireEvent.click(toggle())
    first.unmount()
    const again = render(list(keyIn('fold-a')))
    expect(toggle()).toHaveAttribute('aria-expanded', 'false')
    again.unmount()
    const other = render(list(keyIn('fold-b')))
    expect(toggle()).toHaveAttribute('aria-expanded', 'true')
    other.unmount()
    // A list with no key remembers nothing.
    const keyless = render(list())
    fireEvent.click(toggle())
    keyless.unmount()
    render(list())
    expect(toggle()).toHaveAttribute('aria-expanded', 'true')
  })

  it('lays the rows out in the opening render, so the instruction field takes the focus after a settled fold', () => {
    vi.useFakeTimers()
    render(list())
    fireEvent.click(toggle())
    act(() => { vi.advanceTimersByTime(1000) })
    const inner = fold().firstElementChild as HTMLElement
    expect(inner.style.contentVisibility).toBe('hidden')
    // `content-visibility: hidden` refuses focus in a browser (jsdom does not), so
    // record what the field's container says at the moment focus is asked for.
    const seen: string[] = []
    vi.spyOn(HTMLTextAreaElement.prototype, 'focus').mockImplementation(function (this: HTMLTextAreaElement) {
      seen.push((this.closest('[aria-hidden]')!.firstElementChild as HTMLElement).style.contentVisibility)
    })
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    expect(seen).toEqual(['visible'])
  })

  it('opens the fold for an instruction handed back after its list went away', async () => {
    const key = keyIn('fold-c')
    let fail!: (delivered: boolean) => void
    const first = render(list(key, () => new Promise<boolean>(r => { fail = r })))
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    fireEvent.change(screen.getByLabelText('Overall instruction'), { target: { value: 'say it once' } })
    fireEvent.click(toggle())
    fireEvent.click(screen.getByText(/Submit All/))
    first.unmount()
    await act(async () => { fail(false) })
    render(list(key))
    expect(toggle()).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByLabelText('Overall instruction')).toHaveValue('say it once')
  })

  it('follows the panel shown when a mounted list moves to another chat', () => {
    const view = render(list(keyIn('fold-d')))
    fireEvent.click(toggle())
    view.rerender(list(keyIn('fold-e')))
    expect(toggle()).toHaveAttribute('aria-expanded', 'true')
    view.rerender(list(keyIn('fold-d')))
    expect(toggle()).toHaveAttribute('aria-expanded', 'false')
  })

  it('opens for a reveal from a row, as a click on its highlight sends, and remembers it open', () => {
    const key = keyIn('fold-f')
    const view = render(list(key))
    fireEvent.click(toggle())
    act(() => { document.querySelector('[data-comment-id="c2"]')!.dispatchEvent(new Event(REVEAL_COMMENT_ROW_EVENT, { bubbles: true })) })
    expect(toggle()).toHaveAttribute('aria-expanded', 'true')
    view.unmount()
    render(list(key))
    expect(toggle()).toHaveAttribute('aria-expanded', 'true')
  })
})
