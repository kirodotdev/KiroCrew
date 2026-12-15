/**
 * A source link's hover bubble: the address until the gateway answers, then
 * `<label>: <title>`. A found title is read once per canonical url, on the first
 * open and never on render, and becomes the link's accessible description. An
 * empty or failed answer keeps the address and is read again on the next open.
 * A failed read also puts a notice with Retry below the hovered link's
 * paragraph, or right after the link where no paragraph holds it; a
 * non-owner's refusal is an empty answer and raises none, and a relayed pane
 * reads nothing.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import MarkdownRenderer from '../components/MarkdownRenderer'
import Clickable from '../components/Clickable'
import { ApiError } from '../api/apiError'
import { api } from '../api/client'
import { queryClient } from '../api/queryClient'
import { LINK_ADDRESS_DELAY_MS } from '../components/markdown/linkAddressTip'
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
    expect(read).toHaveBeenCalledWith(PR_URL)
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
    expect(read).toHaveBeenCalledWith(PR_URL)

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

  it.each([
    ['an empty title', () => Promise.resolve({ title: '' }), false],
    ['a failed read', () => Promise.reject(new Error('503')), true],
  ])('keeps the address on %s and reads again on the next open', async (_case, answer, failed) => {
    const read = stubTitle(answer)
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    expect(screen.getByRole('tooltip')).toHaveTextContent(PR_URL)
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
  ])('puts %s below the paragraph with a Retry that reads again', async (_case, error) => {
    const read = stubTitle(() => Promise.reject(error()))
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    expect(screen.getByRole('tooltip')).toHaveTextContent(PR_URL)

    // Still there once the bubble closes, in the slot below the chip's paragraph.
    fireEvent.mouseLeave(chip)
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(notice()).toHaveTextContent(FAILED)
    const paragraph = chip.closest('p')!
    expect(paragraph).not.toContainElement(notice())
    expect(paragraph.nextElementSibling).toHaveAttribute('data-paragraph-notices')
    expect(paragraph.nextElementSibling).toContainElement(notice())

    let resolve: (value: { title: string }) => void = () => {}
    read.mockImplementation(() => new Promise(r => { resolve = r }))
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    // The notice, and the Retry a keyboard user just pressed, hold while it reads.
    expect(notice()).toHaveTextContent(FAILED)
    expect(screen.getByRole('button', { name: 'Retry' })).toHaveAttribute('aria-busy', 'true')

    resolve({ title: 'Fix the flaky test' })
    await settle()
    expect(notice()).toBeNull()
    expect(chip).toHaveAccessibleDescription('o/r#12: Fix the flaky test')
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
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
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

  it('keeps the notice out of the sentence, so a selection of it never quotes the notice', async () => {
    stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    render(<MarkdownRenderer content={`See ${PR_URL} before you merge.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    fireEvent.mouseLeave(chip)
    expect(notice()).toHaveTextContent(FAILED)

    // What an artifact comment saves as its quote: the selected range's text.
    const sentence = document.createRange()
    sentence.selectNodeContents(chip.closest('p')!)
    expect(sentence.toString()).toBe('See o/r#12 before you merge.')
  })

  it('without a paragraph slot (a tight list item) puts the notice right after the chip', async () => {
    stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    render(<MarkdownRenderer content={`- See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    expect(notice()).toHaveTextContent(FAILED)
    expect(document.querySelector('[data-paragraph-notices]')).toBeNull()
    expect(chip.closest('li')).toContainElement(notice())
    expect(chip.closest('.mc-md-ref-chip')).not.toContainElement(notice())
  })

  it('keeps a click on a busy Retry from reaching a clickable host row', async () => {
    const read = stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    const openRow = vi.fn()
    render(<Clickable onClick={openRow}><MarkdownRenderer content={`See ${PR_URL} now.`} /></Clickable>)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()

    let resolve: (value: { title: string }) => void = () => {}
    read.mockImplementation(() => new Promise(r => { resolve = r }))
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await settle()
    const retry = screen.getByRole('button', { name: 'Retry' })
    expect(retry).toHaveAttribute('aria-busy', 'true')
    fireEvent.click(retry)
    expect(read).toHaveBeenCalledTimes(2)
    expect(openRow).not.toHaveBeenCalled()

    resolve({ title: 'Fix the flaky test' })
    await settle()
    expect(notice()).toBeNull()
  })

  it('raises the notice for the hovered link only, not every link to that change', async () => {
    stubTitle(() => Promise.reject(new ApiError(504, 'Gateway Timeout')))
    render(<MarkdownRenderer content={`See ${PR_URL}.\n\nAnd again ${PR_URL}.`} />)
    const [first, second] = screen.getAllByRole('link', { name: /o\/r#12/ })
    await hover(first)
    await settle()
    const notices = screen.getAllByTestId('source-title-error')
    expect(notices).toHaveLength(1)
    expect(first.compareDocumentPosition(notices[0]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(second.compareDocumentPosition(notices[0]) & Node.DOCUMENT_POSITION_PRECEDING).toBeTruthy()
  })

  it('names a Jira chip by its key and reads its canonical url', async () => {
    const read = stubTitle(() => Promise.resolve({ title: 'Crash on start' }))
    render(<MarkdownRenderer content="Tracked in https://acme.atlassian.net/browse/PROJ-9 today." />)
    await hover(screen.getByRole('link', { name: /PROJ-9/ }))
    await settle()
    expect(read).toHaveBeenCalledWith('https://acme.atlassian.net/browse/PROJ-9')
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
