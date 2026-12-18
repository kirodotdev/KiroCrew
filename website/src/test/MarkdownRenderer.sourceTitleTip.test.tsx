/**
 * A source link's hover bubble: the address until the gateway answers, then
 * `<label>: <title>`. A found title is read once per canonical url, on the first
 * open and never on render, and becomes the link's accessible description. An
 * empty or failed answer keeps the address and is read again on the next open.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { api } from '../api/client'
import { queryClient } from '../api/queryClient'
import { LINK_ADDRESS_DELAY_MS } from '../components/markdown/linkAddressTip'
import { registerSourceProvider, resetSourceProvidersForTests, type SourceProviderDescriptor } from '../utils/pullRequestLinks'

const PR_URL = 'https://github.com/o/r/pull/12'

beforeEach(() => {
  vi.useFakeTimers()
  queryClient.clear()
})
afterEach(() => {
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
    ['an empty title', () => Promise.resolve({ title: '' })],
    ['a failed read', () => Promise.reject(new Error('503'))],
  ])('keeps the address on %s and reads again on the next open', async (_case, answer) => {
    const read = stubTitle(answer)
    render(<MarkdownRenderer content={`See ${PR_URL} now.`} />)
    const chip = screen.getByRole('link', { name: /o\/r#12/ })
    await hover(chip)
    await settle()
    expect(screen.getByRole('tooltip')).toHaveTextContent(PR_URL)
    expect(chip).not.toHaveAttribute('aria-describedby')

    read.mockImplementation(() => Promise.resolve({ title: 'Fix the flaky test' }))
    fireEvent.mouseLeave(chip)
    await hover(chip)
    await settle()
    expect(read).toHaveBeenCalledTimes(2)
    expect(screen.getByRole('tooltip')).toHaveTextContent('o/r#12: Fix the flaky test')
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
