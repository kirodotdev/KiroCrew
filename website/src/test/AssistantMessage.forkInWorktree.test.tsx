import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { defaultScheduler, notifyManager } from '@tanstack/react-query'
import AssistantMessage from '../pages/chat/AssistantMessage'
import { api } from '../api/client'
import { renderWithProviders } from './helpers'

vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div data-testid="md">{content}</div>,
}))
vi.mock('../hooks/useSmoothStream', () => ({
  useSmoothStream: (content: string) => content,
}))

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { act(() => { vi.runAllTimers() }); vi.useRealTimers() })

// Radix opens the More menu on POINTERDOWN, not click.
const openOverflow = () => fireEvent.pointerDown(
  screen.getByTitle('More actions'), { button: 0, ctrlKey: false, pointerType: 'mouse' },
)

describe('AssistantMessage fork into a new folder entry', () => {
  const menuProps = { content: 'x'.repeat(80), isStreaming: false, slotRunning: false }
  const stable = { forkIndex: 7, forkMessageId: 'row-42' }

  it('comes last among the fork entries, says where the copy goes, and hands the fork point to its own handler', async () => {
    const onFork = vi.fn()
    const onForkInWorktree = vi.fn()
    render(<AssistantMessage {...menuProps} {...stable} onFork={onFork} onForkWithModel={vi.fn()} onForkWithMemoryMode={vi.fn()} forkSourceMemoryMode="persistent" onForkInWorktree={onForkInWorktree} forkWorktreeName="acme-shop" forkWorktreeParent="/home/dev/code" />)
    openOverflow()
    const order = screen.getAllByRole('menuitem').map(i => i.getAttribute('data-testid')).filter(id => id?.startsWith('fork-'))
    expect(order).toContain('fork-from-here')
    expect(order[order.length - 1]).toBe('fork-in-worktree')
    const entry = screen.getByTestId('fork-in-worktree')
    expect(entry).toHaveTextContent('Fork into a new folder')
    expect(screen.getByTestId('fork-in-worktree-hint').textContent).toBe('Starts a new chat in a copy of acme-shop, in /home/dev/code.')
    await act(async () => { fireEvent.click(entry) })
    expect(onForkInWorktree).toHaveBeenCalledWith(7, 'row-42')
    expect(onFork).not.toHaveBeenCalled()
  })

  it('stays open on its row while the copy is made, then closes', async () => {
    let settle!: (opened: boolean) => void
    const onForkInWorktree = vi.fn(() => new Promise<boolean>(res => { settle = res }))
    render(<AssistantMessage {...menuProps} {...stable} onFork={vi.fn()} onForkInWorktree={onForkInWorktree} />)
    openOverflow()
    await act(async () => { fireEvent.click(screen.getByTestId('fork-in-worktree')) })
    expect(screen.getByTestId('fork-in-worktree')).toHaveTextContent('Forking…')
    expect(screen.getByTestId('fork-in-worktree').querySelector('svg.lucide-loader-circle')).toBeInTheDocument()
    // A second press while it runs starts nothing.
    await act(async () => { fireEvent.click(screen.getByTestId('fork-in-worktree')) })
    expect(onForkInWorktree).toHaveBeenCalledTimes(1)
    await act(async () => { settle(true) })
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('keeps the menu inside a phone screen, where its line would otherwise run past the edge', () => {
    const longName = 'a'.repeat(80)
    const longParent = `/${'b'.repeat(80)}`
    render(<AssistantMessage {...menuProps} {...stable} onFork={vi.fn()} onForkInWorktree={vi.fn()} forkWorktreeName={longName} forkWorktreeParent={longParent} />)
    openOverflow()
    // jsdom has no layout, so the cap and the wrap are pinned by their classes, as for the other fork lines.
    expect(screen.getByRole('menu')).toHaveClass('max-w-[min(20rem,calc(100vw_-_1rem))]')
    const hint = screen.getByTestId('fork-in-worktree-hint')
    expect(hint).toHaveTextContent(longName)
    expect(hint).toHaveTextContent(longParent)
    // A folder name or a path is one word, so the line breaks anywhere rather than past the menu's edge.
    expect(hint).toHaveClass('max-w-full', '[overflow-wrap:anywhere]')
    expect(hint.closest('.whitespace-nowrap, .truncate')).toBeNull()
  })

  it('is not offered without the handler, which the host passes only for a repository root', () => {
    render(<AssistantMessage {...menuProps} {...stable} onFork={vi.fn()} onForkWithModel={vi.fn()} />)
    openOverflow()
    expect(screen.getByTestId('fork-with-model')).toBeInTheDocument()
    expect(screen.queryByTestId('fork-in-worktree')).toBeNull()
    expect(screen.getByRole('menu')).not.toHaveClass('max-w-[min(20rem,calc(100vw_-_1rem))]')
  })
})

describe('AssistantMessage fork into a new folder count of changed files', () => {
  const props = { content: 'x'.repeat(80), isStreaming: false, slotRunning: false, forkIndex: 7, forkMessageId: 'row-42', onFork: vi.fn(), onForkInWorktree: vi.fn(), forkWorktreeName: 'acme-shop', forkWorktreeParent: '/home/dev/code', forkWorktreeProject: '/home/dev/code/acme-shop' }
  const file = (path: string, staged = false) => ({ path, status: 'M', staged })
  // React Query hands results over on a scheduler; as microtasks, one awaited act settles a read.
  beforeEach(() => { notifyManager.setScheduler(queueMicrotask) })
  afterEach(() => { notifyManager.setScheduler(defaultScheduler) })

  it.each([
    ['one changed file', { repo: true, files: [file('a.ts')] }, '1 changed file is not copied.'],
    ['a file both staged and changed again, which the status lists twice', { repo: true, files: [file('a.ts', true), file('a.ts'), file('b.ts'), { path: 'c.ts', status: '?', staged: false }] }, '3 changed files are not copied.'],
    ['more changed files than the status lists', { repo: true, truncated: true, files: [file('a.ts', true), file('a.ts'), file('b.ts')] }, '2+ changed files are not copied.'],
  ])('counts %s under the line, in plain text, since the copy leaves them out', async (_name, status, said) => {
    const read = vi.spyOn(api, 'projectGitStatus').mockResolvedValue(status)
    renderWithProviders(<AssistantMessage {...props} />)
    openOverflow()
    await act(async () => {})
    expect(read).toHaveBeenCalledWith('/home/dev/code/acme-shop')
    const changed = screen.getByTestId('fork-in-worktree-changed')
    expect(changed.textContent).toBe(said)
    expect(changed).toHaveClass('block', 'text-text')
    // Inside the line the entry is described by, so a screen reader hears it with the entry.
    expect(screen.getByTestId('fork-in-worktree-hint')).toContainElement(changed)
    expect(screen.getByTestId('fork-in-worktree-hint').textContent).toBe(`Starts a new chat in a copy of acme-shop, in /home/dev/code.${said}`)
  })

  it.each([
    ['no file changed', () => Promise.resolve({ repo: true, files: [] })],
    ['the status cannot be read', () => Promise.reject(new Error('git failed'))],
  ])('adds nothing when %s', async (_name, answer) => {
    vi.spyOn(api, 'projectGitStatus').mockImplementation(answer)
    renderWithProviders(<AssistantMessage {...props} />)
    openOverflow()
    await act(async () => {})
    expect(screen.queryByTestId('fork-in-worktree-changed')).toBeNull()
    expect(screen.getByTestId('fork-in-worktree-hint').textContent).toBe('Starts a new chat in a copy of acme-shop, in /home/dev/code.')
  })

  it('reads the status again each time the menu opens, and drops the count when that read fails', async () => {
    const read = vi.spyOn(api, 'projectGitStatus').mockResolvedValue({ repo: true, files: [file('a.ts')] })
    // The shipped client keeps a read fresh for 30 s, so a count from an earlier open would show.
    renderWithProviders(<AssistantMessage {...props} />, { queryDefaults: { staleTime: 30_000 } })
    const reopen = async () => {
      // No timer runs here: the faked clock stays put, so the last read is still fresh.
      fireEvent.keyDown(screen.getByRole('menu'), { key: 'Escape' })
      await act(async () => {})
      expect(screen.queryByRole('menu')).toBeNull()
      openOverflow()
      await act(async () => {})
    }
    openOverflow()
    await act(async () => {})
    expect(screen.getByTestId('fork-in-worktree-changed').textContent).toBe('1 changed file is not copied.')
    read.mockResolvedValue({ repo: true, files: [file('a.ts'), file('b.ts')] })
    await reopen()
    expect(read).toHaveBeenCalledTimes(2)
    expect(screen.getByTestId('fork-in-worktree-changed').textContent).toBe('2 changed files are not copied.')
    // React Query keeps the last answer after a failed read, which may no longer be true.
    read.mockRejectedValue(new Error('git failed'))
    await reopen()
    expect(read).toHaveBeenCalledTimes(3)
    expect(screen.queryByTestId('fork-in-worktree-changed')).toBeNull()
  })
})
