/**
 * A source link's hover bubble: the address until the gateway answers, then
 * `<label>: <title>`. A found title is read once per canonical url, on the first
 * open and never on render, and becomes the link's accessible description. An
 * empty or failed answer keeps the address and is read again on the next open.
 * A read that fails while the link's bubble is open also opens a notice with
 * no control that shows the address too, in a popover anchored to the hovered
 * or focused link, outside the rendered Markdown; one that fails after the
 * bubble closed opens nothing. The notice takes the bubble's place and closes
 * with it (the pointer or focus leaving, Escape, a scroll that moves the link,
 * another link's bubble opening), so at most one shows at a time, and the
 * next open reads again. A non-owner's
 * refusal is an empty answer and raises none, and a relayed pane reads
 * nothing. The bubble and the notice clamp the address to three lines. A
 * caller change forgets every title and a read in flight, never sends one still
 * waiting at the read gate, and a failure after
 * it raises a notice only under a link opened since. The read runs while the
 * browser reports offline.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { onlineManager } from '@tanstack/react-query'
import MarkdownRenderer from '../components/MarkdownRenderer'
import Clickable from '../components/Clickable'
import { ApiError } from '../api/apiError'
import { api, __resetAuthRecoveryStateForTests } from '../api/client'
import { queryClient } from '../api/queryClient'
import { READ_GATE_WIDTH, gatedRead } from '../api/readGate'
import { LINK_ADDRESS_DELAY_MS } from '../components/markdown/linkAddressTip'
import { sourceTitleQueryKey } from '../components/markdown/sourceTitleTip'
import { registerSourceProvider, resetSourceProvidersForTests, type SourceProviderDescriptor } from '../utils/pullRequestLinks'

const pane = vi.hoisted(() => ({ relayed: false }))
vi.mock('../lib/basePath', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/basePath')>()),
  isRelayedPane: () => pane.relayed,
}))

const PR_URL = 'https://github.com/o/r/pull/12'

beforeEach(() => {
  vi.useFakeTimers()
  queryClient.clear()
})
afterEach(() => {
  pane.relayed = false
  onlineManager.setOnline(true)
  vi.restoreAllMocks()
  resetSourceProvidersForTests()
  queryClient.clear()
  vi.useRealTimers()
})

/** Rest the pointer on `el` until its bubble opens, then let the read settle. */
async function hover(el: Element) {
  fireEvent.mouseEnter(el)
  await act(async () => { await vi.advanceTimersByTimeAsync(LINK_ADDRESS_DELAY_MS) })
}

async function settle() {
  await act(async () => { await vi.advanceTimersByTimeAsync(10) })
}

function stubTitle(answer: () => Promise<{ title: string }>) {
  return vi.spyOn(api, 'sourceTitle').mockImplementation(answer)
}

const FAILED = "Couldn't load this link's title."
const notice = () => screen.queryByTestId('source-title-error')

describe('source chip title bubble', () => {
  it('reads nothing until the bubble first opens', async () => {
    const read = stubTitle(() => Promise.resolve({ title: 'Fix the flaky test' }))
    render(<MarkdownRenderer content={`See ${PR_URL} and ${PR_URL}.`} />)
    expect(read).not.toHaveBeenCalled()

    const [chip] = screen.getAllByRole('link', { name: /o\/r#12/ })
    fireEvent.mouseEnter(chip)
    fireEvent.mouseLeave(chip)
    await act(async () => { await vi.advanceTimersByTimeAsync(LINK_ADDRESS_DELAY_MS) })
    expect(read).not.toHaveBeenCalled()
  })

  it('makes a found title the link\'s accessible description', async () => {
    stubTitle(() => Promise.resolve({ title: 'Fix the flaky test' }))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    expect(chip).not.toHaveAttribute('aria-describedby')

    await hover(chip)
    await settle()
    fireEvent.mouseLeave(chip)
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(chip).toHaveAccessibleDescription('o/r#12: Fix the flaky test')
  })

  it('keeps a found title outside the rendered Markdown text', async () => {
    stubTitle(() => Promise.resolve({ title: 'Fix the flaky test' }))
    const { container } = render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })

    await hover(chip)
    await settle()
    expect(container).not.toHaveTextContent('Fix the flaky test')
  })

  it('opens on keyboard focus, reads the title, and closes on Escape', async () => {
    const read = stubTitle(() => Promise.resolve({ title: 'Fix the flaky test' }))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })

    act(() => { chip.focus() })
    await settle()
    expect(read).toHaveBeenCalledWith(PR_URL, expect.any(AbortSignal))
    expect(screen.getByRole('tooltip')).toHaveTextContent('o/r#12: Fix the flaky test')

    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('titles a link whose text the author wrote', async () => {
    stubTitle(() => Promise.resolve({ title: 'Fix the flaky test' }))
    render(<MarkdownRenderer content={`See [the fix](${PR_URL}) now.`} />)
    await hover(screen.getByRole('link', { name: /the fix/ }))
    await settle()
    expect(screen.getByRole('tooltip')).toHaveTextContent('o/r#12: Fix the flaky test')
  })

  it('shows the address while loading, then the chip label and the title', async () => {
    let resolve: (value: { title: string }) => void = () => {}
    const read = stubTitle(() => new Promise(r => { resolve = r }))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    expect(chip).not.toHaveAttribute('title')

    await hover(chip)
    expect(screen.getByRole('tooltip')).toHaveTextContent(PR_URL)
    expect(read).toHaveBeenCalledWith(PR_URL, expect.any(AbortSignal))

    resolve({ title: 'Fix the flaky test' })
    await settle()
    expect(screen.getByRole('tooltip')).toHaveTextContent('o/r#12: Fix the flaky test')
  })

  it('reads one url once, across hovers and chips', async () => {
    const read = stubTitle(() => Promise.resolve({ title: 'Fix the flaky test' }))
    render(<MarkdownRenderer content={`See ${PR_URL} and again ${PR_URL}.`} />)
    const [first, second] = screen.getAllByRole('link', { name: /o\/r#12/ })

    await hover(first)
    fireEvent.mouseLeave(first)
    await hover(first)
    fireEvent.mouseLeave(first)
    await hover(second)
    expect(screen.getByRole('tooltip')).toHaveTextContent('o/r#12: Fix the flaky test')
    expect(read).toHaveBeenCalledTimes(1)
  })

  it('forgets found titles, and a read in flight, when the caller may have changed', async () => {
    const read = stubTitle(() => Promise.resolve({ title: 'Fix the flaky test' }))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    fireEvent.mouseLeave(chip)
    expect(chip).toHaveAccessibleDescription('o/r#12: Fix the flaky test')

    // What this tab does when another tab of the origin announces a sign-in.
    act(() => { __resetAuthRecoveryStateForTests() })
    await settle()
    expect(chip).not.toHaveAttribute('aria-describedby')
    expect(screen.queryByText('o/r#12: Fix the flaky test')).toBeNull()

    let resolve: (value: { title: string }) => void = () => {}
    read.mockImplementation(() => new Promise(r => { resolve = r }))
    await hover(chip)
    expect(read).toHaveBeenCalledTimes(2)
    act(() => { __resetAuthRecoveryStateForTests() })
    resolve({ title: 'Fix the flaky test' })
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    expect(screen.getByRole('tooltip')).toHaveTextContent(PR_URL)
    expect(chip).not.toHaveAttribute('aria-describedby')
  })

  it('never sends a read still waiting at the read gate when the caller may have changed', async () => {
    const sent = vi.spyOn(globalThis, 'fetch').mockImplementation(() => new Promise<Response>(() => {}))
    const titlePosts = () => sent.mock.calls.filter(([input]) => String(input).includes('/api/source/title'))
    const frees: Array<() => void> = []
    const held = Array.from({ length: READ_GATE_WIDTH }, () => gatedRead('/api/held', null, () =>
      new Promise<Response>(r => { frees.push(() => r(new Response(null, { status: 204 }))) })))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    expect(queryClient.isFetching({ queryKey: sourceTitleQueryKey(PR_URL) })).toBe(1)
    expect(titlePosts()).toHaveLength(0)

    act(() => { __resetAuthRecoveryStateForTests() })
    for (const free of frees) free()
    await Promise.all(held)
    await settle()
    expect(titlePosts()).toHaveLength(0)

    fireEvent.mouseLeave(chip)
    await hover(chip)
    await settle()
    expect(titlePosts()).toHaveLength(1)
  })

  it.each([
    ['an empty title', () => Promise.resolve({ title: '' }), false],
    ['a failed read', () => Promise.reject(new Error('503')), true],
  ])('keeps the address on %s and reads again on the next open', async (_case, answer, failed) => {
    const read = stubTitle(answer)
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    // A failed read's notice takes the bubble's place and shows the address there.
    expect(screen.queryByRole('tooltip') === null).toBe(failed)
    expect(failed ? notice() : screen.getByRole('tooltip')).toHaveTextContent(PR_URL)
    expect(chip).not.toHaveAttribute('aria-describedby')
    expect(notice() !== null).toBe(failed)

    read.mockImplementation(() => Promise.resolve({ title: 'Fix the flaky test' }))
    fireEvent.mouseLeave(chip)
    await hover(chip)
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    expect(screen.getByRole('tooltip')).toHaveTextContent('o/r#12: Fix the flaky test')
    expect(notice()).toBeNull()
  })

  it.each([
    ['a proxy 504', () => new ApiError(504, 'Gateway Timeout')],
    ['a 403 with another code', () => new ApiError(403, 'Denied', JSON.stringify({ error: 'Denied', code: 'mode_disabled_by_policy' }))],
  ])('puts %s in a popover that takes no focus, and a re-hover reads again', async (_case, error) => {
    const read = stubTitle(() => Promise.reject(error()))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    // The notice takes the bubble's place, with the address in it, in its popover,
    // with focus left where it was and nothing in it to take focus.
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(notice()).toHaveTextContent(PR_URL)
    expect(notice()).toHaveTextContent(FAILED)
    const popover = screen.getByRole('dialog', { name: FAILED })
    expect(popover).toContainElement(notice())
    expect(popover).not.toContainElement(document.activeElement as HTMLElement)
    expect(within(popover).queryAllByRole('button')).toHaveLength(0)

    fireEvent.mouseLeave(chip)
    expect(notice()).toBeNull()

    let resolve: (value: { title: string }) => void = () => {}
    read.mockImplementation(() => new Promise(r => { resolve = r }))
    await hover(chip)
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    // While that read runs, the bubble shows the address.
    expect(notice()).toBeNull()
    expect(screen.getByRole('tooltip')).toHaveTextContent(PR_URL)

    resolve({ title: 'Fix the flaky test' })
    await settle()
    expect(notice()).toBeNull()
    expect(screen.getByRole('tooltip')).toHaveTextContent('o/r#12: Fix the flaky test')
    expect(chip).toHaveAccessibleDescription('o/r#12: Fix the flaky test')
  })

  it('reads the title and raises its failure while the browser reports offline', async () => {
    const read = stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    onlineManager.setOnline(false)
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    await hover(screen.getByRole('link', { name: /o\/r#12/ }))
    await settle()
    expect(read).toHaveBeenCalledWith(PR_URL, expect.any(AbortSignal))
    expect(notice()).toHaveTextContent(FAILED)
  })

  it('leaves keyboard focus on the chip while the notice opens and goes', async () => {
    const read = stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })

    act(() => { chip.focus() })
    await settle()
    expect(notice()).toHaveTextContent(FAILED)
    // Nothing in the notice can hold focus, so no way of closing it strands focus there.
    expect(within(screen.getByRole('dialog', { name: FAILED })).queryAllByRole('button')).toHaveLength(0)
    expect(document.activeElement).toBe(chip)

    read.mockImplementation(() => Promise.resolve({ title: 'Fix the flaky test' }))
    act(() => { chip.blur() })
    act(() => { chip.focus() })
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    expect(notice()).toBeNull()
    expect(document.activeElement).toBe(chip)
    expect(screen.getByRole('tooltip')).toHaveTextContent('o/r#12: Fix the flaky test')
  })

  it('closes the bubble with the notice on Escape from the focused chip', async () => {
    stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })

    act(() => { chip.focus() })
    await settle()
    expect(notice()).toHaveTextContent(FAILED)
    expect(document.activeElement).toBe(chip)

    await settle()
    // The key goes to the focused chip and bubbles, as a real press does.
    fireEvent.keyDown(chip, { key: 'Escape' })
    await settle()
    expect(notice()).toBeNull()
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(document.activeElement).toBe(chip)
  })

  it("shows the link's address in the failure notice in the bubble's place, so the notice never hides where the link goes", async () => {
    stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    // The notice takes the bubble's place, so it carries the address.
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(notice()).toHaveTextContent(FAILED)
    expect(notice()).toHaveTextContent(PR_URL)
    // As text: the notice still holds nothing that takes focus.
    const popover = screen.getByRole('dialog', { name: FAILED })
    expect(within(popover).queryAllByRole('link')).toHaveLength(0)
    expect(within(popover).queryAllByRole('button')).toHaveLength(0)
    expect(popover).not.toContainElement(document.activeElement as HTMLElement)
  })

  it('clamps a long address to three lines in the bubble and the failure notice, and keeps all of it in the text', async () => {
    const LONG_URL = `${PR_URL}?q=${'a'.repeat(2000)}`
    let reject: (error: unknown) => void = () => {}
    stubTitle(() => new Promise((_resolve, r) => { reject = r }))
    render(<MarkdownRenderer content={`See ${LONG_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    // The bubble shows the address while the read runs; the failure's notice takes its place.
    const tooltip = screen.getByRole('tooltip')
    expect(tooltip).toHaveTextContent(LONG_URL)
    expect(within(tooltip).getByText(LONG_URL)).toHaveClass('line-clamp-3')

    act(() => { reject(new ApiError(504, 'Gateway Timeout')) })
    await settle()
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(notice()).toHaveTextContent(FAILED)
    expect(notice()).toHaveTextContent(LONG_URL)
    expect(within(notice()!).getByText(LONG_URL)).toHaveClass('line-clamp-3')
    const popover = screen.getByRole('dialog', { name: FAILED })
    expect(within(popover).queryAllByRole('link')).toHaveLength(0)
    expect(within(popover).queryAllByRole('button')).toHaveLength(0)
  })

  it("keeps a non-owner's refusal silent: the address, no notice", async () => {
    // As `jSourceTitle` throws it: the refusal stays out of the journal, but it still rejects.
    const refusal = () => new ApiError(403, 'Only the dashboard owner can do that.', JSON.stringify({ error: 'Only the dashboard owner can do that.', code: 'owner_only' }))
    const read = stubTitle(() => Promise.reject(refusal()))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    expect(screen.getByRole('tooltip')).toHaveTextContent(PR_URL)
    expect(chip).not.toHaveAttribute('aria-describedby')
    expect(notice()).toBeNull()

    fireEvent.mouseLeave(chip)
    await hover(chip)
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    expect(notice()).toBeNull()
    expect(screen.queryByRole('dialog', { name: FAILED })).toBeNull()
  })

  it('reads nothing in a relayed pane, whose relay refuses the route: the address, no notice', async () => {
    pane.relayed = true
    const read = stubTitle(() => Promise.reject(new ApiError(404, 'Not Found')))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    expect(read).not.toHaveBeenCalled()
    expect(screen.getByRole('tooltip')).toHaveTextContent(PR_URL)
    expect(notice()).toBeNull()
  })

  it.each([
    ['a paragraph', `See ${PR_URL} before you merge.\n\nThen ship it.`],
    ['a tight list item', `- See ${PR_URL} before you merge.\n- Then ship it.`],
  ])('keeps the notice outside the rendered Markdown in %s, so a selection never quotes it', async (_case, content) => {
    stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    const { container } = render(<MarkdownRenderer content={content} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    expect(screen.getByTestId('source-title-error')).toHaveTextContent(FAILED)

    expect(container).not.toContainElement(notice())
    expect(container.querySelector('[data-paragraph-notices]')).toBeNull()
    // What a comment saves as its quote: a range's text over the document root,
    // here from the chip's block into the next one.
    const selection = document.createRange()
    selection.selectNodeContents(container)
    expect(selection.toString()).toContain('See o/r#12 before you merge.')
    expect(selection.toString()).toContain('Then ship it.')
    expect(selection.toString()).not.toContain(FAILED)
  })

  it.each([
    ['the pointer leaving', (chip: HTMLElement) => hover(chip), (chip: HTMLElement) => { fireEvent.mouseLeave(chip) }],
    ['Escape', (chip: HTMLElement) => hover(chip), (_chip: HTMLElement) => { fireEvent.keyDown(document, { key: 'Escape' }) }],
    ['the blur of a focused link', async (chip: HTMLElement) => { act(() => { chip.focus() }) }, (chip: HTMLElement) => { act(() => { chip.blur() }) }],
  ])('closes the notice with its bubble on %s until the next read, whose failure shows it again', async (_case, open, close) => {
    const read = stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await open(chip)
    await settle()
    expect(notice()).toHaveTextContent(FAILED)

    close(chip)
    await settle()
    expect(notice()).toBeNull()
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(read).toHaveBeenCalledTimes(1)

    await open(chip)
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    expect(notice()).toHaveTextContent(FAILED)
  })

  it('closes the notice on a scroll that moves its link, not on a scroll elsewhere', async () => {
    const read = stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    render(
      <>
        <div data-testid="transcript"><MarkdownRenderer content={`See ${PR_URL} now.`} /></div>
        <div data-testid="side-panel" />
      </>,
    )
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    expect(notice()).toHaveTextContent(FAILED)

    // A scroller that does not hold the link leaves the popover where it points.
    fireEvent.scroll(screen.getByTestId('side-panel'))
    await settle()
    expect(notice()).toHaveTextContent(FAILED)

    // The link's own pane scrolling would carry the link out from under it.
    fireEvent.scroll(screen.getByTestId('transcript'))
    await settle()
    expect(notice()).toBeNull()

    await hover(chip)
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    expect(notice()).toHaveTextContent(FAILED)
  })

  it("keeps a read's failure closed after a scroll moves its link while it runs", async () => {
    let reject: (error: unknown) => void = () => {}
    const read = stubTitle(() => new Promise((_resolve, r) => { reject = r }))
    render(<div data-testid="transcript"><MarkdownRenderer content={`See ${PR_URL} now.`} /></div>)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    expect(read).toHaveBeenCalledTimes(1)

    // The reader scrolled the link away before the read failed.
    fireEvent.scroll(screen.getByTestId('transcript'))
    reject(new ApiError(504, 'Gateway Timeout'))
    await settle()
    expect(notice()).toBeNull()
  })

  it("keeps a read's failure closed after Escape closes its link's bubble while it runs", async () => {
    let reject: (error: unknown) => void = () => {}
    const read = stubTitle(() => new Promise((_resolve, r) => { reject = r }))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    act(() => { chip.focus() })
    await settle()
    expect(read).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('tooltip')).toHaveTextContent(PR_URL)

    // The key goes to the focused chip and bubbles to the bubble's window listener.
    fireEvent.keyDown(chip, { key: 'Escape' })
    expect(screen.queryByRole('tooltip')).toBeNull()
    act(() => { reject(new ApiError(504, 'Gateway Timeout')) })
    await settle()
    expect(queryClient.getQueryState(sourceTitleQueryKey(PR_URL))?.status).toBe('error')
    expect(notice()).toBeNull()

    read.mockImplementation(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    act(() => { chip.blur() })
    act(() => { chip.focus() })
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    expect(notice()).toHaveTextContent(FAILED)
  })

  it("opens no notice for a failure that lands after its link's bubble closed; the next open reads again and shows its own failure", async () => {
    let reject: (error: unknown) => void = () => {}
    const read = stubTitle(() => new Promise((_resolve, r) => { reject = r }))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    expect(read).toHaveBeenCalledTimes(1)

    // The reader moved on before the read failed.
    fireEvent.mouseLeave(chip)
    act(() => { reject(new ApiError(504, 'Gateway Timeout')) })
    await settle()
    expect(queryClient.getQueryState(sourceTitleQueryKey(PR_URL))?.status).toBe('error')
    expect(notice()).toBeNull()

    read.mockImplementation(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    await hover(chip)
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    expect(notice()).toHaveTextContent(FAILED)
    expect(notice()).toHaveTextContent(PR_URL)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it("opens no notice for another url's earlier failure when an open link's url changes", async () => {
    const OTHER_URL = 'https://github.com/o/r/pull/13'
    await act(async () => {
      await queryClient.fetchQuery({
        queryKey: sourceTitleQueryKey(OTHER_URL),
        queryFn: () => Promise.reject(new ApiError(504, 'Gateway Timeout')),
        retry: false,
      }).catch(() => {})
    })
    expect(queryClient.getQueryState(sourceTitleQueryKey(OTHER_URL))?.errorUpdateCount).toBe(1)
    const read = stubTitle(() => new Promise(() => {}))
    const { rerender } = render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    await hover(screen.getByRole('link', { name: /o\/r#12/ }))
    await settle()
    expect(read).toHaveBeenCalledTimes(1)

    // The message changes under the open bubble: the same link now points at
    // a change whose read failed before this open.
    rerender(<MarkdownRenderer content={`See ${OTHER_URL} now.`} />)
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    expect(read).toHaveBeenLastCalledWith(OTHER_URL, expect.any(AbortSignal))
    expect(notice()).toBeNull()
  })

  it("opens a read's failure after a scroll elsewhere while it runs", async () => {
    let reject: (error: unknown) => void = () => {}
    stubTitle(() => new Promise((_resolve, r) => { reject = r }))
    render(
      <>
        <div data-testid="transcript"><MarkdownRenderer content={`See ${PR_URL} now.`} /></div>
        <div data-testid="side-panel" />
      </>,
    )
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    expect(notice()).toBeNull()

    // This scroll does not move the link.
    fireEvent.scroll(screen.getByTestId('side-panel'))
    reject(new ApiError(504, 'Gateway Timeout'))
    await settle()
    expect(notice()).toHaveTextContent(FAILED)
  })

  it('shows the failure of a read still running when the reader comes back to its scrolled link', async () => {
    let reject: (error: unknown) => void = () => {}
    const read = stubTitle(() => new Promise((_resolve, r) => { reject = r }))
    render(<div data-testid="transcript"><MarkdownRenderer content={`See ${PR_URL} now.`} /></div>)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    fireEvent.scroll(screen.getByTestId('transcript'))
    fireEvent.mouseLeave(chip)

    await hover(chip)
    await settle()
    expect(read).toHaveBeenCalledTimes(1)
    reject(new ApiError(504, 'Gateway Timeout'))
    await settle()
    expect(notice()).toHaveTextContent(FAILED)
  })

  it('keeps a click on the notice from reaching a clickable host row', async () => {
    stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    const openRow = vi.fn()
    render(<Clickable onClick={openRow}><MarkdownRenderer content={`See ${PR_URL} now.`} /></Clickable>)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    fireEvent.click(within(notice()!).getByText(FAILED))
    expect(openRow).not.toHaveBeenCalled()
  })

  it('raises the notice for the hovered link only, not every link to that change', async () => {
    stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    render(<MarkdownRenderer content={`See ${PR_URL}.\n\nAnd again ${PR_URL}.`} />)
    const links = screen.getAllByRole('link', { name: /o\/r#12/ })
    expect(links).toHaveLength(2)
    await hover(links[0])
    await settle()
    const notices = screen.getAllByTestId('source-title-error')
    expect(notices).toHaveLength(1)
    expect(screen.getByRole('dialog', { name: FAILED })).toContainElement(notices[0])
  })

  it("raises a later read's failure on the link that asked, not on one an earlier read answered", async () => {
    const read = stubTitle(() => Promise.resolve({ title: '' }))
    render(<MarkdownRenderer content={`See ${PR_URL} and ${PR_URL}.`} />)
    const [first, second] = screen.getAllByRole('link', { name: /o\/r#12/ })
    await hover(first)
    await settle()
    fireEvent.mouseLeave(first)
    expect(notice()).toBeNull()

    read.mockImplementation(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    await hover(second)
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    expect(screen.queryAllByTestId('source-title-error')).toHaveLength(1)
  })

  it("shows one notice at a time, and it closes with its link's bubble", async () => {
    const read = stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    render(<MarkdownRenderer content={`See ${PR_URL} and ${PR_URL}.`} />)
    const [first, second] = screen.getAllByRole('link', { name: /o\/r#12/ })
    await hover(first)
    await settle()
    expect(screen.queryAllByTestId('source-title-error')).toHaveLength(1)

    // Straight on to the second link: its bubble closes the first one's, notice and all.
    let reject: (error: unknown) => void = () => {}
    read.mockImplementation(() => new Promise((_resolve, r) => { reject = r }))
    await hover(second)
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    // Its own read still runs, so the first link's failure opens no notice here.
    expect(screen.queryAllByTestId('source-title-error')).toHaveLength(0)
    expect(screen.getByRole('tooltip')).toHaveTextContent(PR_URL)

    act(() => { reject(new ApiError(504, 'Gateway Timeout')) })
    await settle()
    expect(screen.queryAllByTestId('source-title-error')).toHaveLength(1)
    expect(screen.queryByRole('tooltip')).toBeNull()

    fireEvent.mouseLeave(second)
    await settle()
    expect(screen.queryAllByTestId('source-title-error')).toHaveLength(0)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('after a caller change, opens a failure only under a link opened since', async () => {
    const read = stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    render(<MarkdownRenderer content={`See ${PR_URL} and ${PR_URL}.`} />)
    const [first, second] = screen.getAllByRole('link', { name: /o\/r#12/ })
    await hover(first)
    await settle()
    fireEvent.mouseLeave(first)
    // The second link opens while the first one's failure stands, so its record counts that one.
    await hover(second)
    await settle()
    expect(screen.queryAllByTestId('source-title-error')).toHaveLength(1)

    act(() => { __resetAuthRecoveryStateForTests() })
    await settle()
    // The reset puts the read back to pending, which closes the notice and shows the bubble again.
    expect(screen.queryAllByTestId('source-title-error')).toHaveLength(0)
    expect(screen.getByRole('tooltip')).toHaveTextContent(PR_URL)

    fireEvent.mouseLeave(second)
    await hover(second)
    await settle()
    expect(read).toHaveBeenCalledTimes(3)
    // Opened since the caller change, the second link shows the failure,
    // in the place of the bubble the pointer holds open.
    expect(screen.queryAllByTestId('source-title-error')).toHaveLength(1)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('names a Jira chip by its key and reads its canonical url', async () => {
    const read = stubTitle(() => Promise.resolve({ title: 'Crash on start' }))
    render(<MarkdownRenderer content="Tracked in https://acme.atlassian.net/browse/PROJ-9 today." />)
    await hover(screen.getByRole('link', { name: /PROJ-9/ }))
    await settle()
    expect(read).toHaveBeenCalledWith('https://acme.atlassian.net/browse/PROJ-9', expect.any(AbortSignal))
    expect(screen.getByRole('tooltip')).toHaveTextContent('PROJ-9: Crash on start')
  })

  it("titles a registered provider's change chip", async () => {
    const descriptor: SourceProviderDescriptor = {
      id: 'acme',
      displayName: 'Acme Review',
      parse(url) {
        const match = url.hostname === 'review.acme.example' ? /^\/cr\/(\d+)$/.exec(url.pathname) : null
        return match
          ? { url: url.href, provider: 'acme', number: Number(match[1]), repo: 'acme', kind: 'change' }
          : null
      },
      chipLabel: link => `T-${link.number}`,
      refLabel: n => `T-${n}`,
      capabilities: { checks: false, mergeState: false, resolveThreads: false, comment: false },
    }
    registerSourceProvider(descriptor)
    stubTitle(() => Promise.resolve({ title: 'Rotate the keys' }))
    render(<MarkdownRenderer content="See https://review.acme.example/cr/45 first." />)
    await hover(screen.getByRole('link', { name: /T-45/ }))
    await settle()
    expect(screen.getByRole('tooltip')).toHaveTextContent('T-45: Rotate the keys')
  })
})
