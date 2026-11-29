import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, fireEvent, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { renderWithProviders } from './helpers'
import { renderToStaticMarkup } from 'react-dom/server'
import ChatInput from '../components/ChatInput'
import { JjIcon } from '../components/BrandIcon'
import { SlotProvider } from '../providers/SlotContext'

// Pins the project-chip branch contract: the active project button
// shows "<folder> · <branch>" so the session's git context is visible without
// opening a picker, and degrades to the folder name alone when there is no
// branch to show (not a repo, git unavailable, path gone).

const defaultProps = {
  value: '',
  onChange: vi.fn(),
  onSend: vi.fn(),
  onProjectClick: vi.fn(),
  project: '/home/u/work/KiroCrew',
}

beforeEach(() => {
  vi.restoreAllMocks()
  localStorage.clear()
})

const chip = () => screen.getByRole('button', { name: /Project: |Select project/ })
const branchBtn = () => screen.getByRole('button', { name: /Cop(y|ied) Git (branch|commit) / })

describe('ChatInput project chip branch label', () => {
  it('renders the branch beside the folder name', () => {
    renderWithProviders(<ChatInput {...defaultProps} projectBranch="feat/example" />)
    expect(chip()).toHaveTextContent('KiroCrew')
    expect(branchBtn()).toHaveTextContent('feat/example')
    expect(chip().getAttribute('title')).toContain('Branch: feat/example')
    expect(chip().getAttribute('title')).toContain('/home/u/work/KiroCrew')
    // A branch icon sits before the name, as the folder icon does, and the
    // tooltip says it is the git branch.
    const icon = screen.getByTestId('composer-branch-icon')
    expect(branchBtn().firstElementChild).toBe(icon)
    expect(icon).toHaveClass('lucide-git-branch')
    expect(branchBtn()).toHaveAttribute('title', 'Copy Git branch')
  })

  it('shows only the folder name when no branch is known', () => {
    renderWithProviders(<ChatInput {...defaultProps} />)
    const btn = chip()
    expect(btn).toHaveTextContent('KiroCrew')
    expect(btn.getAttribute('title')).toBe('Project: /home/u/work/KiroCrew')
    expect(screen.queryByRole('button', { name: /Copy Git branch/ })).not.toBeInTheDocument()
    // No separator glyph without a branch to separate.
    expect(btn.textContent).not.toContain('·')
    expect(screen.queryByTestId('composer-branch-icon')).not.toBeInTheDocument()
  })

  it('labels a detached HEAD as a commit, not a branch', () => {
    renderWithProviders(<ChatInput {...defaultProps} projectBranch="a1b2c3d" projectDetached />)
    expect(branchBtn()).toHaveTextContent('a1b2c3d')
    expect(chip().getAttribute('title')).toContain('Detached HEAD at a1b2c3d')
    expect(chip().getAttribute('title')).not.toContain('Branch:')
    // The copy affordance calls it a commit, not a branch.
    expect(screen.getByRole('button', { name: 'Copy Git commit a1b2c3d' })).toBeInTheDocument()
    expect(screen.getByTestId('composer-branch-icon')).toHaveClass('lucide-git-commit-horizontal')
  })

  it('shows a jj label without calling it a git branch or a detached HEAD', () => {
    // A colocated jj workspace is a detached HEAD to git, so both flags arrive together.
    renderWithProviders(<ChatInput {...defaultProps} projectBranch="kmxnxoxp main" projectDetached projectJj />)
    const title = chip().getAttribute('title')
    expect(title).toBe('Project: /home/u/work/KiroCrew\nkmxnxoxp main')
    expect(title).not.toContain('Branch:')
    expect(title).not.toContain('Detached HEAD')
  })

  it('draws the jj logo on a jj chip and keeps the git icons on git chips', () => {
    const { unmount } = renderWithProviders(<ChatInput {...defaultProps} projectBranch="kmxnxoxp main" projectDetached projectJj />)
    // The jj logo is a one-colour mask over currentColor, not a lucide svg.
    const jj = screen.getByTestId('composer-branch-icon')
    expect(branchBtn().firstElementChild).toBe(jj)
    expect(jj.tagName).toBe('SPAN')
    expect(jj.getAttribute('class')).not.toMatch(/lucide/)
    expect(jj).toHaveClass('shrink-0')
    expect(jj).toHaveAttribute('aria-hidden', 'true')
    expect(jj.style.backgroundColor).toBe('currentcolor')
    expect(jj.style.width).toBe('13px')
    expect(jj.style.height).toBe('13px')
    unmount()
    for (const [detached, cls] of [[false, 'lucide-git-branch'], [true, 'lucide-git-commit-horizontal']] as const) {
      const git = renderWithProviders(<ChatInput {...defaultProps} projectBranch="main" projectDetached={detached} />)
      expect(screen.getByTestId('composer-branch-icon')).toHaveClass(cls)
      git.unmount()
    }
  })

  it('masks the jj icon with the jj logo asset', () => {
    // jsdom drops the mask longhands, so read React's own serialization.
    expect(renderToStaticMarkup(<JjIcon size={13} />)).toMatch(/mask-image:url\(&quot;[^&]*jj-mark\.svg/)
  })

  it('names the same project and branch while a response is running, plus when a pick lands', () => {
    renderWithProviders(<ChatInput {...defaultProps} projectBranch="main" isRunning onStop={vi.fn()} />)
    const btn = chip()
    expect(btn).toBeEnabled()
    expect(btn).toHaveAccessibleName(/Branch: main/)
    expect(btn).toHaveAccessibleName(/This reply finishes in KiroCrew\./)
  })

  it('leaves the branch copyable while a response is running', () => {
    renderWithProviders(<ChatInput {...defaultProps} projectBranch="main" isRunning onStop={vi.fn()} />)
    // Switching project mid-run is unsafe; reading the branch name is not.
    expect(branchBtn()).not.toBeDisabled()
  })

  it('falls back to the full path when the project has no basename', () => {
    renderWithProviders(<ChatInput {...defaultProps} project="/" projectBranch="main" />)
    expect(branchBtn()).toHaveTextContent('main')
  })

  it('does not nest the copy button inside the picker button', () => {
    // A <button> inside a <button> is invalid HTML and browsers collapse it, so
    // the two segments must be siblings.
    renderWithProviders(<ChatInput {...defaultProps} projectBranch="feat/example" />)
    expect(chip().querySelector('button')).toBeNull()
    expect(branchBtn().querySelector('button')).toBeNull()
  })
})

describe('ChatInput project chip branch copy', () => {
  let originalClipboard: PropertyDescriptor | undefined

  const stubClipboard = () => {
    originalClipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    return writeText
  }

  afterEach(() => {
    if (originalClipboard) Object.defineProperty(navigator, 'clipboard', originalClipboard)
    else delete (navigator as { clipboard?: unknown }).clipboard
    originalClipboard = undefined
  })

  it('copies the raw branch name and confirms', async () => {
    const writeText = stubClipboard()
    renderWithProviders(<ChatInput {...defaultProps} projectBranch="feat/example" />)
    fireEvent.click(branchBtn())
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('feat/example'))
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Copied Git branch feat/example' })).toBeInTheDocument(),
    )
  })

  it('copies the untruncated branch name even when the label is clipped', async () => {
    const writeText = stubClipboard()
    const long = 'feat/a-very-long-branch-name-that-the-css-will-visually-truncate'
    renderWithProviders(<ChatInput {...defaultProps} projectBranch={long} />)
    fireEvent.click(branchBtn())
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(long))
  })

  it.each([
    ['one bookmark', 'srmyypoy main', 'srmyypoy'],
    ['many bookmarks, truncated', 'qxktrltk feature/release-train-01-aaaa feature/release-train-02-aa...', 'qxktrltk'],
    ['no bookmarks', 'kmxnxoxp', 'kmxnxoxp'],
  ])('copies only the jj change id with %s', async (_case, label, changeId) => {
    const writeText = stubClipboard()
    renderWithProviders(<ChatInput {...defaultProps} projectBranch={label} projectDetached projectJj />)
    expect(branchBtn()).toHaveTextContent(label)
    fireEvent.click(branchBtn())
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(changeId))
    expect(writeText).toHaveBeenCalledTimes(1)
  })

  it('copies only the git branch name', async () => {
    const writeText = stubClipboard()
    renderWithProviders(<ChatInput {...defaultProps} projectBranch="main" />)
    fireEvent.click(branchBtn())
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('main'))
    expect(writeText).toHaveBeenCalledTimes(1)
  })

  it('withholds confirmation when both clipboard paths fail', async () => {
    originalClipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    const writeText = vi.fn().mockRejectedValue(new DOMException('denied', 'NotAllowedError'))
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })

    const originalExecCommand = Object.getOwnPropertyDescriptor(document, 'execCommand')
    const execCommand = vi.fn().mockReturnValue(false)
    Object.defineProperty(document, 'execCommand', { value: execCommand, configurable: true })
    try {
      renderWithProviders(<ChatInput {...defaultProps} projectBranch="feat/example" />)
      fireEvent.click(branchBtn())
      await waitFor(() => expect(execCommand).toHaveBeenCalledWith('copy'))
      expect(screen.getByRole('button', { name: 'Copy Git branch feat/example' })).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Copied Git branch feat/example' })).not.toBeInTheDocument()
    } finally {
      if (originalExecCommand) Object.defineProperty(document, 'execCommand', originalExecCommand)
      else delete (document as { execCommand?: unknown }).execCommand
    }
  })

  it('clicking the branch does not open the project picker', async () => {
    stubClipboard()
    const onProjectClick = vi.fn()
    renderWithProviders(
      <ChatInput {...defaultProps} onProjectClick={onProjectClick} projectBranch="feat/example" />,
    )
    fireEvent.click(branchBtn())
    // The copy settles into its confirmation; the picker never opened on the way.
    await screen.findByRole('button', { name: 'Copied Git branch feat/example' })
    expect(onProjectClick).not.toHaveBeenCalled()
  })

  it('clicking the folder segment still opens the picker', () => {
    stubClipboard()
    const onProjectClick = vi.fn()
    renderWithProviders(
      <ChatInput {...defaultProps} onProjectClick={onProjectClick} projectBranch="feat/example" />,
    )
    fireEvent.click(chip())
    expect(onProjectClick).toHaveBeenCalled()
  })

  it('keeps the message input focused while copying the branch', async () => {
    // A real pointer click moves focus to the pressed button before `click`
    // fires. The copy button cancels that transfer on mousedown so a user who
    // is mid-sentence can copy the branch and keep typing. `userEvent`
    // replays the full mousedown -> focus -> mouseup -> click sequence;
    // `fireEvent.click` alone would never move focus and could not fail here.
    const user = userEvent.setup()
    const writeText = stubClipboard()
    renderWithProviders(<ChatInput {...defaultProps} projectBranch="feat/example" />)
    const input = screen.getByRole('textbox', { name: 'Message input' })
    act(() => input.focus())

    await user.click(branchBtn())

    expect(input).toHaveFocus()
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('feat/example'))
    await screen.findByRole('button', { name: 'Copied Git branch feat/example' })
    expect(input).toHaveFocus()
  })
})

// #7263: a project pick made while a response is streaming is staged, not
// refused -- the project route arms a deferred reset that the NEXT turn
// consumes -- so the chip stays clickable mid-turn and says when the change
// lands. The model chip follows the same contract (#23217): a mid-turn pick
// is committed and applied from the next message, so its chip stays enabled.
// The agent chip alone stays locked: its route still answers 409.
describe('ChatInput project chip while a response is running', () => {
  it('stays enabled, opens the picker, and says the change applies from the next response', () => {
    const onProjectClick = vi.fn()
    renderWithProviders(<ChatInput {...defaultProps} onProjectClick={onProjectClick} isRunning onStop={vi.fn()} />)
    const btn = chip()
    expect(btn).toBeEnabled()
    const title = btn.getAttribute('title') || ''
    expect(title).toContain('Project: /home/u/work/KiroCrew')
    expect(title).toContain('Your next message runs in the project you pick. This reply finishes in KiroCrew.\nLinks in this reply will open in the project you pick.') // brand-ok: KiroCrew is the fixture folder name
    expect(btn.getAttribute('aria-label')).toBe(title)
    fireEvent.click(btn)
    expect(onProjectClick).toHaveBeenCalledTimes(1)
  })

  it('omits the next-response line when no response is running', () => {
    renderWithProviders(<ChatInput {...defaultProps} />)
    expect(chip().getAttribute('title')).not.toContain('This reply finishes')
  })

  it('stays locked when only attached sub-agents keep the composer busy', () => {
    const onProjectClick = vi.fn()
    renderWithProviders(<ChatInput {...defaultProps} onProjectClick={onProjectClick} isRunning projectLocked onStop={vi.fn()} />)
    const btn = chip()
    expect(btn).toBeDisabled()
    expect(btn.getAttribute('title')).not.toContain('This reply finishes')
    expect(btn.getAttribute('title')).toContain("The project can't change while sub-agents are running.")
    expect(btn.getAttribute('aria-label')).toBe(btn.getAttribute('title'))
    fireEvent.click(btn)
    expect(onProjectClick).not.toHaveBeenCalled()
  })

  it('names the project the reply started in after a mid-turn pick', () => {
    const { rerender } = renderWithProviders(<ChatInput {...defaultProps} isRunning onStop={vi.fn()} />)
    // The pick lands while the reply runs: the chip follows the picked project,
    // but the tooltip keeps naming the directory the running reply is in.
    rerender(<ChatInput {...defaultProps} project="/home/u/work/OtherRepo" isRunning onStop={vi.fn()} />)
    const title = chip().getAttribute('title') || ''
    expect(title).toContain('Project: /home/u/work/OtherRepo')
    expect(title).toContain('This reply finishes in KiroCrew.') // brand-ok: KiroCrew is the fixture folder name
    // The next reply snapshots the project it starts in.
    rerender(<ChatInput {...defaultProps} project="/home/u/work/OtherRepo" onStop={vi.fn()} />)
    rerender(<ChatInput {...defaultProps} project="/home/u/work/OtherRepo" isRunning onStop={vi.fn()} />)
    expect(chip().getAttribute('title')).toContain('This reply finishes in OtherRepo.')
  })

  it('re-takes the start project when the composer moves to another running chat', () => {
    const inSlot = (slot: string, project: string) => (
      <SlotProvider slotId={slot}>
        <ChatInput {...defaultProps} project={project} isRunning onStop={vi.fn()} />
      </SlotProvider>
    )
    const { rerender } = renderWithProviders(inSlot('chat-a', '/home/u/work/KiroCrew'))
    expect(chip().getAttribute('title')).toContain('This reply finishes in KiroCrew.') // brand-ok: fixture folder name
    // Both chats are running, so isRunning never flips; the slot change alone
    // must move the snapshot to the other chat's project.
    rerender(inSlot('chat-b', '/home/u/work/OtherRepo'))
    expect(chip().getAttribute('title')).toContain('This reply finishes in OtherRepo.')
  })

  it('keeps the agent chip locked mid-turn while the model chip stays enabled', () => {
    renderWithProviders(
      <ChatInput {...defaultProps} isRunning onStop={vi.fn()} agentName="kirocrew" onAgentClick={vi.fn()} modelName="claude-sonnet-4" onModelClick={vi.fn()} />,
    )
    expect(screen.getByRole('button', { name: /switch agents/ })).toBeDisabled()
    expect(screen.getByTestId('composer-model-chip')).toBeEnabled()
  })
})
