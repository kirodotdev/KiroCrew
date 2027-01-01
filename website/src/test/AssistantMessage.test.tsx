import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { render, screen, fireEvent, act, cleanup, within } from '@testing-library/react'
import AssistantMessage, { fmtTurnElapsed, fmtTurnModel } from '../pages/chat/AssistantMessage'
import { fmtCredits } from '../i18n/format'
import { i18next } from '../i18n/all'
import { parseOptions } from '../app-sdk/protocol'
// Imported from the defining module, not the `protocol` barrel, which deliberately
// does not re-export a g-flagged regex. Only `.source` is read below — a string
// copy — so the shared `lastIndex` this const's own docs warn about is untouched.
import { OPTION_MARKER_PATTERN_SOURCE } from '../app-sdk/protocol/optionMarker'

// Mock MarkdownRenderer to avoid complex markdown parsing in tests
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content, redactions, blockedLinks }: { content: string; redactions?: unknown; blockedLinks?: unknown }) => (
    <div data-testid="md" data-redactions={JSON.stringify(redactions ?? null)} data-blocked-links={JSON.stringify(blockedLinks ?? null)}>{content}</div>
  ),
}))
// Mock useSmoothStream to passthrough — its rAF loop conflicts with vi.useFakeTimers()
vi.mock('../hooks/useSmoothStream', () => ({
  useSmoothStream: (content: string) => content,
}))
vi.mock('../utils/shareUrl', () => ({ copySessionLink: vi.fn().mockResolvedValue(undefined) }))
import { copySessionLink } from '../utils/shareUrl'
vi.mock('../utils/clipboard', () => ({ copyToClipboard: vi.fn().mockResolvedValue(undefined) }))
import { copyToClipboard } from '../utils/clipboard'

beforeEach(() => {
  vi.useFakeTimers()
  vi.mocked(copyToClipboard).mockReset().mockResolvedValue(true)
})
afterEach(() => { act(() => { vi.runAllTimers() }); vi.useRealTimers() })

describe('AssistantMessage', () => {
  it('opens with an offscreen speaker heading so the reply is a transcript landmark', () => {
    // The transcript's only structure for a screen reader: bubble alignment is
    // announced as nothing, so without this the reader cannot tell who is
    // speaking or step between turns with the H key.
    render(<AssistantMessage content="Hello world" isStreaming={false} slotRunning={false} />)
    const heading = screen.getByRole('heading', { name: 'Kiro Crew' })
    expect(heading.tagName).toBe('H2')
    expect(heading.className).toContain('sr-only')
  })

  it("names the host's speaker in the heading when one is given", () => {
    // A crewmate's chat wraps the reply in a group named for the crewmate; the
    // heading inside must not contradict it with the product name.
    render(<AssistantMessage content="Hello world" isStreaming={false} slotRunning={false} speakerName="Radar" />)
    expect(screen.getByRole('heading', { name: 'Radar' }).className).toContain('sr-only')
    expect(screen.queryByRole('heading', { name: 'Kiro Crew' })).toBeNull()
  })

  it('renders markdown content', () => {
    render(<AssistantMessage content="Hello world" isStreaming={false} slotRunning={false} />)
    expect(screen.getByTestId('md')).toHaveTextContent('Hello world')
  })

  it('offers Read aloud for a short nonblank completed reply and sends its exact content', () => {
    const onSpeak = vi.fn()
    render(<AssistantMessage content="Done." isStreaming={false} slotRunning={false} onSpeak={onSpeak} />)
    expect(screen.queryByTitle(/^Copy as Markdown/)).not.toBeInTheDocument()
    fireEvent.pointerDown(screen.getByTitle('More actions'), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    const readAloud = screen.getByRole('menuitem', { name: 'Read aloud' })
    expect(readAloud).toHaveAttribute('aria-description', 'Read message aloud')
    fireEvent.click(readAloud)
    expect(onSpeak).toHaveBeenCalledWith('Done.')
  })

  it('does not offer Read aloud for a blank completed reply', () => {
    render(<AssistantMessage content={' \n\t '} isStreaming={false} slotRunning={false} onSpeak={vi.fn()} />)
    expect(screen.queryByTestId('assistant-more-actions')).not.toBeInTheDocument()
    expect(screen.getByTitle(/^Copy as Markdown/)).toBeInTheDocument()
  })

  it('distinguishes copying reply text from copying its message link', async () => {
    render(<AssistantMessage content="Done." isStreaming={false} slotRunning={false}
      onSpeak={vi.fn()} messageTs="2026-09-07T12:00:00Z" slotKey="chat-a" slotTitle="My chat" />)
    fireEvent.click(screen.getByRole('button', { name: 'Copy link to message' }))
    expect(copySessionLink).toHaveBeenCalledWith('chat-a', 'My chat', '2026-09-07T12:00:00Z', undefined)
    fireEvent.pointerDown(screen.getByTitle('More actions'), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(screen.getByTestId('copy-message-menu-item'))
    await act(async () => {})
    expect(copyToClipboard).toHaveBeenCalledWith('Done.')
    expect(screen.getByTestId('copy-message-menu-item')).toHaveTextContent('Copied')
  })

  it.each([
    ['short', 'Done.', {}],
    ['raw', 'x'.repeat(30), {}],
    ['regenerate', 'Done.', { onRegenerate: vi.fn() }],
  ])('swaps Copy for More without growing a %s footer', (_case, content, extra) => {
    const base = render(<AssistantMessage content={content} isStreaming={false} slotRunning={false} {...extra} />)
    const baseButtons = base.container.querySelectorAll('[data-role="assistant"] > .opacity-0 button').length
    cleanup()
    const voiced = render(<AssistantMessage content={content} isStreaming={false} slotRunning={false} onSpeak={vi.fn()} {...extra} />)
    const voicedButtons = voiced.container.querySelectorAll('[data-role="assistant"] > .opacity-0 button').length
    expect(voicedButtons).toBe(baseButtons)
    expect(screen.queryByTitle(/^Copy as Markdown/)).not.toBeInTheDocument()
    expect(screen.getByTestId('assistant-more-actions')).toBeInTheDocument()
  })

  it('keeps synthetic-menu success visible and exposes no governed actions', async () => {
    vi.mocked(copyToClipboard).mockResolvedValueOnce(true)
    render(<AssistantMessage content="Done." isStreaming={false} slotRunning={false} onSpeak={vi.fn()} shareEnabled />)
    fireEvent.pointerDown(screen.getByTitle('More actions'), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(screen.getByTestId('copy-message-menu-item'))
    await act(async () => {})
    expect(screen.getByTestId('copy-message-menu-item')).toHaveTextContent('Copied')
    expect(screen.queryByTestId('share-message')).not.toBeInTheDocument()
    expect(screen.queryByTestId('fork-from-here')).not.toBeInTheDocument()
  })

  it.each(['resolved false', 'rejected'])('surfaces a persistent ErrorNotice when synthetic-menu Copy is %s and clears it on retry', async (outcome) => {
    if (outcome === 'resolved false') vi.mocked(copyToClipboard).mockResolvedValueOnce(false)
    else vi.mocked(copyToClipboard).mockRejectedValueOnce(new Error('refused'))
    vi.mocked(copyToClipboard).mockResolvedValueOnce(true)
    render(<AssistantMessage content="Done." isStreaming={false} slotRunning={false} onSpeak={vi.fn()} />)
    fireEvent.pointerDown(screen.getByTitle('More actions'), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(screen.getByTestId('copy-message-menu-item'))
    await act(async () => {})
    const alert = screen.getByRole('alert')
    expect(alert).toHaveTextContent('Copy failed. Select the text and copy it manually.')
    expect(alert.closest('[role="menu"]')).toBeNull()
    expect(screen.getByTitle('More actions')).toHaveAttribute('aria-expanded', 'false')
    act(() => { vi.advanceTimersByTime(2000) })
    expect(screen.getByRole('alert')).toBeInTheDocument()
    fireEvent.pointerDown(screen.getByTitle('More actions'), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(screen.getByTestId('copy-message-menu-item'))
    await act(async () => {})
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('surfaces inline Copy failure without stealing focus to the existing More trigger', async () => {
    vi.mocked(copyToClipboard).mockResolvedValueOnce(false)
    render(<AssistantMessage content="Done." isStreaming={false} slotRunning={false} onFork={vi.fn()} forkIndex={0} shareEnabled />)
    const copy = screen.getByTitle(/^Copy as Markdown/)
    copy.focus()
    fireEvent.click(copy)
    await act(async () => {})
    expect(screen.getByRole('alert')).toHaveTextContent('Copy failed. Select the text and copy it manually.')
    expect(copy).toHaveFocus()
    expect(screen.getByTitle('More actions')).not.toHaveFocus()
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('does not reopen a controlled More menu after its footer becomes unavailable', () => {
    const onSpeak = vi.fn()
    const { rerender } = render(<AssistantMessage content="Done." isStreaming={false} slotRunning={false} onSpeak={onSpeak} />)
    fireEvent.pointerDown(screen.getByTitle('More actions'), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    expect(screen.getByTitle('More actions')).toHaveAttribute('aria-expanded', 'true')
    rerender(<AssistantMessage content="Done." isStreaming slotRunning onSpeak={onSpeak} />)
    expect(screen.queryByTitle('More actions')).not.toBeInTheDocument()
    rerender(<AssistantMessage content="Done." isStreaming={false} slotRunning={false} onSpeak={onSpeak} />)
    expect(screen.getByTitle('More actions')).toHaveAttribute('aria-expanded', 'false')
  })

  it('does not add streaming-cursor class (replaced by inline gradient)', () => {
    const { container } = render(<AssistantMessage content="typing…" isStreaming={true} slotRunning={true} />)
    expect(container.querySelector('.streaming-cursor')).not.toBeInTheDocument()
  })

  it('does not render inline option buttons (options are surfaced via FollowUpBar now)', () => {
    render(<AssistantMessage content="Pick [OPTIONS: Alpha|Beta]" isStreaming={false} slotRunning={false} />)
    expect(screen.queryByText('Alpha')).not.toBeInTheDocument()
    expect(screen.queryByText('Beta')).not.toBeInTheDocument()
    expect(screen.queryByText(/Send/)).not.toBeInTheDocument()
  })

  // Regression: OPTION_MARKER_RE anchors on a closing bracket that ends the line,
  // so a half-arrived marker can't match it and used to type itself out as prose
  // for the width of the marker line before flipping to pills at turn end.
  it('hides a half-streamed [OPTIONS: marker from the streamed text', () => {
    render(<AssistantMessage content={'All done.\n\n[OPTIONS: Merge it now | Show me the d'} isStreaming={true} slotRunning={true} />)
    expect(screen.getByTestId('md')).toHaveTextContent('All done.')
    expect(screen.getByTestId('md').textContent).not.toMatch(/\[OPTION/i)
  })

  // …but on a FINISHED message an unterminated marker is real content (prose about
  // the syntax, or a truncated turn), so it must render as written.
  it('keeps an unterminated marker once the message is no longer streaming', () => {
    render(<AssistantMessage content={'The tag looks like [OPTIONS: A | B'} isStreaming={false} slotRunning={false} />)
    expect(screen.getByTestId('md')).toHaveTextContent('[OPTIONS: A | B')
  })

  it('shows "Use as Plan" button for valid plan JSON', () => {
    const planContent = '<!-- plan_task_id:test-123 -->\nHere is the plan:\n```json\n[{"title":"Step 1","description":"Do thing"}]\n```'
    render(<AssistantMessage content={planContent} isStreaming={false} slotRunning={false} planTaskId="test-123" onApplyPlan={() => Promise.resolve(true)} />)
    expect(screen.getByText(/Use as Plan/)).toBeInTheDocument()
  })

  it('does not show plan button while streaming', () => {
    const planContent = '```json\n[{"title":"Step 1","description":"Do thing"}]\n```'
    render(<AssistantMessage content={planContent} isStreaming={true} slotRunning={true} planTaskId="test-123" onApplyPlan={() => Promise.resolve(true)} />)
    expect(screen.queryByText(/Use as Plan/)).not.toBeInTheDocument()
  })

  it('shows regenerate button when onRegenerate is provided and not streaming/running', () => {
    const onRegenerate = vi.fn()
    render(<AssistantMessage content="Hi" isStreaming={false} slotRunning={false} onRegenerate={onRegenerate} />)
    const btn = screen.getByTitle('Regenerate')
    expect(btn).toBeInTheDocument()
    fireEvent.click(btn)
    expect(onRegenerate).toHaveBeenCalledTimes(1)
  })

  it('hides regenerate button while slot is running', () => {
    render(<AssistantMessage content="Hi" isStreaming={false} slotRunning={true} onRegenerate={() => {}} />)
    expect(screen.queryByTitle('Regenerate')).not.toBeInTheDocument()
  })

  it('shows variant arrows when multiple variants exist and calls onSwitchVariant', () => {
    const onSwitch = vi.fn()
    const variants = [{ content: 'v1' }, { content: 'v2' }, { content: 'v3' }]
    render(<AssistantMessage content="v2" isStreaming={false} slotRunning={false} variants={variants} variantIdx={1} onSwitchVariant={onSwitch} />)
    expect(screen.getByText('2/3')).toBeInTheDocument()
    fireEvent.click(screen.getByTitle('Previous version'))
    expect(onSwitch).toHaveBeenCalledWith(0)
    fireEvent.click(screen.getByTitle('Next version'))
    expect(onSwitch).toHaveBeenCalledWith(2)
  })

  it('disables previous arrow at first variant', () => {
    const variants = [{ content: 'v1' }, { content: 'v2' }]
    render(<AssistantMessage content="v1" isStreaming={false} slotRunning={false} variants={variants} variantIdx={0} onSwitchVariant={() => {}} />)
    expect(screen.getByTitle('Previous version')).toBeDisabled()
    expect(screen.getByTitle('Next version')).not.toBeDisabled()
  })

  it('does not render variant arrows when only one variant', () => {
    const variants = [{ content: 'v1' }]
    render(<AssistantMessage content="v1" isStreaming={false} slotRunning={false} variants={variants} variantIdx={0} onSwitchVariant={() => {}} />)
    expect(screen.queryByTitle('Previous version')).not.toBeInTheDocument()
    expect(screen.queryByTitle('Next version')).not.toBeInTheDocument()
  })

  it('keeps keyboard focus on the version arrows when Previous or Next goes disabled', () => {
    const variants = [{ content: 'v1' }, { content: 'v2' }]
    render(<AssistantMessage content="v2" isStreaming={false} variants={variants} variantIdx={1} />)
    const prev = screen.getByTitle('Previous version')
    const next = screen.getByTitle('Next version')
    // Previous onto the first version disables it, so focus moves to Next.
    act(() => { prev.focus() })
    fireEvent.click(prev)
    expect(screen.getByText('1/2')).toBeInTheDocument()
    expect(prev).toBeDisabled()
    expect(document.activeElement).toBe(next)
    // Next back onto the last version disables it, so focus moves to Previous.
    fireEvent.click(next)
    expect(screen.getByText('2/2')).toBeInTheDocument()
    expect(next).toBeDisabled()
    expect(document.activeElement).toBe(prev)
  })

  it('disables variant arrows when slotRunning', () => {
    const variants = [{ content: 'v1' }, { content: 'v2' }, { content: 'v3' }]
    render(<AssistantMessage content="v2" isStreaming={false} variants={variants} variantIdx={1} onSwitchVariant={() => {}} slotRunning={true} />)
    expect(screen.getByTitle('Previous version')).toBeDisabled()
    expect(screen.getByTitle('Next version')).toBeDisabled()
  })

  it('does not show regenerate button when onRegenerate not provided', () => {
    render(<AssistantMessage content="hello" isStreaming={false} slotRunning={false} />)
    expect(screen.queryByTitle('Regenerate')).not.toBeInTheDocument()
  })

  it('shows read-only variant nav when onSwitchVariant not provided', () => {
    const variants = [{ content: 'v1' }, { content: 'v2' }]
    render(<AssistantMessage content="v1" isStreaming={false} variants={variants} variantIdx={0} />)
    expect(screen.getByTitle('Previous version')).toBeInTheDocument()
  })

  it('defaults to last variant index when variantIdx omitted', () => {
    const variants = [{ content: 'v1' }, { content: 'v2' }, { content: 'v3' }]
    render(<AssistantMessage content="v3" isStreaming={false} variants={variants} onSwitchVariant={() => {}} />)
    expect(screen.getByText('3/3')).toBeInTheDocument()
  })

  it('local variant browsing changes displayed content without calling API', () => {
    const variants = [{ content: 'version one text' }, { content: 'version two text' }]
    render(<AssistantMessage content="version two text" isStreaming={false} variants={variants} variantIdx={1} />)
    expect(screen.getByText('2/2')).toBeInTheDocument()
    fireEvent.click(screen.getByTitle('Previous version'))
    expect(screen.getByText('1/2')).toBeInTheDocument()
    expect(screen.getByTestId('md')).toHaveTextContent('version one text')
  })

  it('local variant browsing takes each variant\'s credential records with its text', () => {
    // A record describes one text: showing variant one beside the row's records
    // would pair a lock tag with a value that text never held.
    const rowRecords = [{ ordinal: 0, rule: 'jwt' }]
    const v1Records = [{ ordinal: 0, rule: 'private_key' }]
    const variants = [
      { content: 'version one text', redactions: v1Records },
      { content: 'version two text' },
    ]
    render(<AssistantMessage content="version two text" isStreaming={false} variants={variants} variantIdx={1} redactions={rowRecords} />)
    expect(screen.getByTestId('md').dataset.redactions).toBe(JSON.stringify(rowRecords))
    fireEvent.click(screen.getByTitle('Previous version'))
    expect(screen.getByTestId('md').dataset.redactions).toBe(JSON.stringify(v1Records))
  })

  it('local variant browsing takes each variant\'s blocked-link records with its text', () => {
    // A record describes one text: showing variant one beside the row's records
    // would draw a link that text never held as blocked, and leave its own live.
    const rowRecords = [{ domain: 'row.example.com' }]
    const v1Records = [{ domain: 'one.example.com' }]
    const variants = [
      { content: 'version one text', link_blocks: v1Records },
      { content: 'version two text' },
    ]
    render(<AssistantMessage content="version two text" isStreaming={false} variants={variants} variantIdx={1} blockedLinks={rowRecords} />)
    expect(screen.getByTestId('md').dataset.blockedLinks).toBe(JSON.stringify(rowRecords))
    fireEvent.click(screen.getByTitle('Previous version'))
    expect(screen.getByTestId('md').dataset.blockedLinks).toBe(JSON.stringify(v1Records))
  })

  it('calls onSwitchVariant for last message but uses local state for older messages', () => {
    const apiSwitch = vi.fn()
    const variants = [{ content: 'v1' }, { content: 'v2' }]
    const { unmount } = render(<AssistantMessage content="v2" isStreaming={false} variants={variants} variantIdx={1} onSwitchVariant={apiSwitch} />)
    fireEvent.click(screen.getByTitle('Previous version'))
    expect(apiSwitch).toHaveBeenCalledWith(0)
    unmount()
    render(<AssistantMessage content="v2" isStreaming={false} variants={variants} variantIdx={1} />)
    fireEvent.click(screen.getByTitle('Previous version'))
    expect(screen.getByTestId('md')).toHaveTextContent('v1')
  })

  /* Unavailable legacy actions and immediately available stable-ID actions share
   * the overflow trigger. Fully loaded index actions keep the existing row buttons.
   * Radix opens on POINTERDOWN, not click. */
  const openOverflow = () => fireEvent.pointerDown(
    screen.getByTitle('More actions'), { button: 0, ctrlKey: false, pointerType: 'mouse' },
  )

  it('renders fork action when onFork is provided and calls it on click', async () => {
    const onFork = vi.fn()
    render(<AssistantMessage content="Hello world" isStreaming={false} slotRunning={false} onFork={onFork} forkIndex={0} />)
    await act(async () => { fireEvent.click(screen.getByTitle('Fork conversation from here')) })
    expect(onFork).toHaveBeenCalledTimes(1)
    expect(onFork).toHaveBeenCalledWith(0)
  })

  it('forwards stable message ids from active overflow items', async () => {
    const onFork = vi.fn()
    render(
      <AssistantMessage
        content="Hello world"
        isStreaming={false}
        slotRunning={false}
        onFork={onFork}
       
        forkIndex={7}
        forkMessageId="row-42"
      />,
    )
    expect(screen.queryByTitle('Fork conversation from here')).not.toBeInTheDocument()
    const more = screen.getByTestId('assistant-more-actions')
    const row = screen.getByTitle(/^Copy as Markdown/).parentElement as HTMLElement
    // IN the row for the AVAILABLE state: this state removed the row's
    // dedicated fork button in favour of this menu, so the trigger inside
    // does not grow the row, which is what the out-of-row placement exists to
    // prevent. A second reveal row carried its own `mt-1`, and with
    // HOVER_NONE_ACTIONS_ROW_CLS making these rows permanently visible at 44px
    // on touch it added a full row of height to EVERY completed turn's footer:
    // rows above a reader growing by that much is a page-scale downward
    // displacement the first time they re-measure.
    expect(row).toContainElement(more)

    openOverflow()
    const forkItem = screen.getByTestId('fork-from-here')
    expect(forkItem).not.toHaveAttribute('aria-disabled')
    expect(screen.queryByTestId('fork-unavailable-reason')).not.toBeInTheDocument()
    await act(async () => { fireEvent.click(forkItem) })
    expect(onFork).toHaveBeenCalledWith(7, 'row-42')
  })

  it('does not render fork button when onFork is undefined', () => {
    render(<AssistantMessage content="Hello world" isStreaming={false} slotRunning={false} />)
    expect(screen.queryByTitle('Fork conversation from here')).not.toBeInTheDocument()
  })

  it('does not grow the pre-existing footer row when forkIndex is undefined', () => {
    const onFork = vi.fn()
    const { container } = render(<AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} onFork={onFork} onSpeak={vi.fn()} onRegenerate={vi.fn()} />)
    // `max-two-buttons-per-row` measures what the diff ADDS: a bounded window must
    // not put more controls in this row than a fully loaded one does.
    const bounded = container.querySelectorAll('button').length
    // The bounded row collapses fork into the overflow trigger, so it carries no more
    // controls than a loaded row, which is what this gate measures.
    expect(screen.queryAllByTitle('Fork conversation from here')).toHaveLength(0)
    expect(screen.getAllByTitle('More actions').length).toBeGreaterThan(0)
    cleanup()
    const { container: full } = render(<AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} onFork={onFork} onSpeak={vi.fn()} onRegenerate={vi.fn()} forkIndex={0} shareEnabled />)
    const loaded = full.querySelectorAll('button').length
    expect(bounded).toBeLessThanOrEqual(loaded)
    // A loaded row restores fork in place, exactly as the base branch had it.
    // The overflow trigger stays: it is Share's permanent home, in its own row
    // (while governance permits Share -- see the social_share block below).
    expect(screen.getByTitle('Fork conversation from here').tagName).toBe('BUTTON')
    expect(screen.queryAllByTitle('More actions')).toHaveLength(1)
  })

  it('keeps the overflow trigger IN the footer action row in every state', () => {
    // Upstream placed it BELOW the row so the row could not grow by a control.
    // The below-row placement is a second `ACTIONS_REVEAL_CLS` row carrying its
    // own `mt-1`, and HOVER_NONE_ACTIONS_ROW_CLS makes these rows permanently
    // visible with 44px targets on touch — so it added a full row of height to
    // EVERY completed turn's footer. Rows above a reader growing by that much
    // is a page-scale downward displacement the first time they re-measure
    // (reported from a phone at the moment a turn ended), and splitting the
    // placement by state ALSO gave neighbouring messages visibly different
    // footers. One row, same shape in every state, is the contract now.
    const props = { content: 'x'.repeat(80), isStreaming: false, slotRunning: false, onSpeak: vi.fn(), onRegenerate: vi.fn() }
    render(<AssistantMessage {...props} onFork={vi.fn()} onLoadEarlier={vi.fn()} />)
    const row = screen.getByTitle(/^Copy as Markdown/).parentElement as HTMLElement
    expect(row).toContainElement(screen.getByTestId('assistant-more-actions'))
    // …and it is the ONLY reveal row: no sibling row was added below it.
    const rows = document.querySelectorAll('[data-role="assistant"] .opacity-0')
    expect(rows.length).toBe(1)
  })

  it('renders no fork affordance at all when the handler is absent (embedded co-author pane)', () => {
    // ChatPage passes onFork as undefined when `embedded` —
    // an embedded pane (an app's chat panel, artifact chat) forking would
    // mint a top-level session in the Sessions tab and silently switch the
    // GLOBAL active slot. With no handler, neither the row button nor the
    // unavailable-state overflow menu may render.
    render(<AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} forkIndex={2} />)
    expect(screen.queryByTestId('fork-from-here')).not.toBeInTheDocument()
    expect(screen.queryByTestId('assistant-more-actions')).not.toBeInTheDocument()
    cleanup()
    // Same with no forkIndex: the onFork overflow branch must also stay
    // closed when the handler is undefined.
    render(<AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} />)
    expect(screen.queryByTestId('fork-from-here')).not.toBeInTheDocument()
    expect(screen.queryByTestId('assistant-more-actions')).not.toBeInTheDocument()
  })

  it('keeps an unavailable fork item reachable, so its reason can actually be read', () => {
    // Radix sets data-disabled AND pointer-events-none for a `disabled` item, so the
    // reason would be unreachable by keyboard nav and by hover alike.
    const onFork = vi.fn()
    render(<AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} onFork={onFork} onLoadEarlier={vi.fn()} />)
    openOverflow()
    const forkItem = screen.getByTestId('fork-from-here')
    expect(forkItem).toHaveAttribute('role', 'menuitem')
    expect(forkItem).toHaveAttribute('aria-disabled', 'true')
    expect(forkItem).not.toHaveAttribute('data-disabled')
    expect(forkItem.textContent).toContain('Fork conversation from here')
    // The reason is VISIBLE text, not a tooltip: a keyboard user arrow-navigating here
    // gets the why without a pointer, and `title` alone would have hidden it from them.
    const reason = screen.getByTestId('fork-unavailable-reason')
    // At its true INCREMENT: one activation pages ONE page, so "load earlier
    // history" over-promised on a chat that needs many selects.
    expect(reason.textContent).toBe('Select to load the next page of earlier history')
    expect(forkItem).toHaveAttribute('aria-describedby', reason.id)
    expect(forkItem).not.toHaveAttribute('title')
    // Reachable is not actionable: the guarded onSelect still refuses to fork.
    fireEvent.click(forkItem)
    expect(onFork).not.toHaveBeenCalled()
  })

  it('states a refusal, not an inert remedy, while the cursor names the chat we left', () => {
    // canForkAtWindow is false in TWO states; only more-history can page, so ChatPage
    // passes no handler for the other. "Select to load" there is an action that no-ops.
    const onFork = vi.fn()
    render(<AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} onFork={onFork} />)
    openOverflow()
    const reason = screen.getByTestId('fork-unavailable-reason')
    expect(reason.textContent).toBe('Available once this chat finishes opening')
    expect(reason.textContent).not.toMatch(/select to load/i)
    fireEvent.click(screen.getByTestId('fork-from-here'))
    expect(onFork).not.toHaveBeenCalled()
  })

  it('uses the singular noun at count=1, so the remedy does not read as broken copy', () => {
    // i18next selects `_one`/`_other` from the `count` var; one un-suffixed key renders
    // "1 earlier messages remain", which reads as a defect to the reader it is helping.
    render(<AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} onFork={vi.fn()} onLoadEarlier={vi.fn()} earlierRemaining={1} />)
    openOverflow()
    const reason = screen.getByTestId('fork-unavailable-reason')
    expect(reason.textContent).toContain('1 earlier message remains')
    expect(reason.textContent).not.toMatch(/1 earlier messages/)
  })

  it('states the remaining distance, so repeated paging reads as converging', () => {
    // One activation pages ONE page, so without a count a long session is N blind selects.
    render(<AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} onFork={vi.fn()} onLoadEarlier={vi.fn()} earlierRemaining={2400} />)
    openOverflow()
    const reason = screen.getByTestId('fork-unavailable-reason')
    expect(reason.textContent).toContain('2400')
    // Still stated as an action: the capture harness asserts this phrasing survives.
    expect(reason.textContent).toMatch(/load earlier history/i)
  })

  it('routes an unavailable fork item to the remedy it names', () => {
    // The reason names a control at the TOP of the transcript, so selecting the item
    // has to take the reader there -- stating a fix and doing nothing is the defect.
    const onFork = vi.fn()
    const onLoadEarlier = vi.fn()
    render(<AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} onFork={onFork} onLoadEarlier={onLoadEarlier} />)
    openOverflow()
    fireEvent.click(screen.getByTestId('fork-from-here'))
    expect(onLoadEarlier).toHaveBeenCalledTimes(1)
    expect(onFork).not.toHaveBeenCalled()
  })

  it('keeps paging from ONE select instead of one page per select', () => {
    // A remedy that advances one page per deliberate re-select is a treadmill on
    // exactly the long chats the bound targets. One select owns the whole walk.
    const onFork = vi.fn()
    const onLoadEarlier = vi.fn()
    const at = (remaining: number) => (
      <AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} onFork={onFork} onLoadEarlier={onLoadEarlier} earlierRemaining={remaining} />
    )
    const view = render(at(30))
    openOverflow()
    fireEvent.click(screen.getByTestId('fork-from-here'))
    expect(onLoadEarlier).toHaveBeenCalledTimes(1)
    // Each landed page shrinks the remainder; paging continues with NO further select.
    view.rerender(at(20))
    expect(onLoadEarlier).toHaveBeenCalledTimes(2)
    view.rerender(at(10))
    expect(onLoadEarlier).toHaveBeenCalledTimes(3)
    expect(onFork).not.toHaveBeenCalled()
  })

  it('stops paging the moment the fork target resolves', () => {
    // Termination arm 1: an index means the row is in the window, so keep walking
    // past it and the reader pages history they never asked for.
    const onFork = vi.fn()
    const onLoadEarlier = vi.fn()
    const at = (remaining: number, forkIndex?: number) => (
      <AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} onFork={onFork} onLoadEarlier={onLoadEarlier} earlierRemaining={remaining} forkIndex={forkIndex} />
    )
    const view = render(at(30))
    openOverflow()
    fireEvent.click(screen.getByTestId('fork-from-here'))
    expect(onLoadEarlier).toHaveBeenCalledTimes(1)
    view.rerender(at(20, 7))
    expect(onLoadEarlier).toHaveBeenCalledTimes(1)
  })

  it('stops paging when a landed page did not shrink the remainder', () => {
    // Termination arm 2, deliberately NOT a page cap: a cap false-reports distant
    // but reachable rows. No progress is the honest signal that walking cannot help.
    const onFork = vi.fn()
    const onLoadEarlier = vi.fn()
    const at = (remaining: number) => (
      <AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} onFork={onFork} onLoadEarlier={onLoadEarlier} earlierRemaining={remaining} />
    )
    const view = render(at(30))
    openOverflow()
    fireEvent.click(screen.getByTestId('fork-from-here'))
    expect(onLoadEarlier).toHaveBeenCalledTimes(1)
    view.rerender(at(20))
    expect(onLoadEarlier).toHaveBeenCalledTimes(2)
    // Remainder unchanged: the walk is not advancing, so it must stop rather than spin.
    view.rerender(at(20))
    expect(onLoadEarlier).toHaveBeenCalledTimes(2)
    view.rerender(at(20))
    expect(onLoadEarlier).toHaveBeenCalledTimes(2)
  })

  it('does NOT route to the remedy once fork is available', async () => {
    // Negative control for the branch above: with an index the item must fork, and
    // must not divert to paging.
    const onFork = vi.fn()
    const onLoadEarlier = vi.fn()
    render(<AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} onFork={onFork} forkIndex={3} onLoadEarlier={onLoadEarlier} />)
    await act(async () => { fireEvent.click(screen.getByTestId('fork-from-here')) })
    expect(onFork).toHaveBeenCalledWith(3)
    expect(onLoadEarlier).not.toHaveBeenCalled()
    // With no reason to state, neither the visible line nor its reference exists.
    expect(screen.queryByTestId('fork-unavailable-reason')).toBeNull()
    expect(screen.getByTestId('fork-from-here')).not.toHaveAttribute('aria-describedby')
  })

  it('restores fork as a ROW button once the window is loaded, so the everyday case stays one click', async () => {
    // The menu exists for the UNAVAILABLE state's visible reason; routing the available
    // controls through it taxed every fully-loaded chat with an extra open.
    const onFork = vi.fn()
    render(<AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} onFork={onFork} forkIndex={4} shareEnabled />)
    // Reachable WITHOUT opening anything, and as a row button rather than a menu item.
    const fork = screen.getByTitle('Fork conversation from here')
    expect(fork.tagName).toBe('BUTTON')
    expect(fork).not.toHaveAttribute('role', 'menuitem')
    // The trigger survives as Share's home, but fork is not inside it.
    expect(screen.queryAllByTitle('More actions')).toHaveLength(1)
    await act(async () => { fireEvent.click(fork) })
    expect(onFork).toHaveBeenCalledWith(4)
  })

  it('keeps the menu treatment for the UNAVAILABLE state, reason and remedy intact', () => {
    // Negative control that matters most: making fork look operable without an index
    // re-opens the trust hole the cursor threading exists to close.
    const onLoadEarlier = vi.fn()
    const onFork = vi.fn()
    render(<AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} onFork={onFork} onLoadEarlier={onLoadEarlier} />)
    // No row button may appear while the index is unknown.
    expect(screen.queryByTitle('Fork conversation from here')).toBeNull()
    expect(screen.getAllByTitle('More actions').length).toBeGreaterThan(0)
    openOverflow()
    const forkItem = screen.getByTestId('fork-from-here')
    expect(forkItem).toHaveAttribute('role', 'menuitem')
    expect(forkItem).toHaveAttribute('aria-disabled', 'true')
    expect(forkItem).toHaveAttribute('aria-describedby')
    expect(screen.getByTestId('fork-unavailable-reason').textContent).toBeTruthy()
    fireEvent.click(forkItem)
    expect(onLoadEarlier).toHaveBeenCalledTimes(1)
    expect(onFork).not.toHaveBeenCalled()
  })

  it('mounts the overflow trigger whenever a fork handler exists, with its item only in the unavailable state', () => {
    // Share lives in the menu, whose presence follows the fork handler:
    // a top-level chat always passes it, an embedded pane does not and
    // carries no per-message actions at all (Share included).
    const variants = [{ content: 'ready' }, { content: 'ok' }]
    const short = 'ready'
    // 1. No handlers at all (embedded pane / app-SDK renderer): no trigger.
    const a = render(<AssistantMessage content={short} isStreaming={false} slotRunning={false} variants={variants} />)
    expect(screen.queryByTitle('More actions')).toBeNull()
    a.unmount()
    // 2. Handler but NO index: the trigger appears -- the item's action is the remedy.
    const b = render(<AssistantMessage content={short} isStreaming={false} slotRunning={false} onFork={vi.fn()} variants={variants} />)
    expect(screen.getAllByTitle('More actions').length).toBeGreaterThan(0)
    b.unmount()
    // 3. Actionable fork: the control returns to the row; the trigger stays for Share.
    const c = render(<AssistantMessage content={short} isStreaming={false} slotRunning={false} onFork={vi.fn()} forkIndex={0} variants={variants} shareEnabled />)
    expect(screen.getAllByTitle('More actions')).toHaveLength(1)
    expect(screen.getByTitle('Fork conversation from here').tagName).toBe('BUTTON')
    c.unmount()
    // 4. Raw-view remains a row button while Speak joins the existing menu.
    const d = render(<AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} onSpeak={vi.fn()} onFork={vi.fn()} variants={variants} />)
    expect(screen.getAllByTitle('More actions')).toHaveLength(1)
    expect(screen.getByTitle('Show raw markdown')).toBeTruthy()
    expect(screen.getByTitle(/^Copy as Markdown/)).toBeTruthy()
    openOverflow()
    expect(screen.getByTestId('speak-message')).toHaveTextContent('Read aloud')
    d.unmount()
    // 5. Fork unavailable keeps its disabled-in-place explanation, as documented.
    render(<AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} onFork={vi.fn()} variants={variants} />)
    openOverflow()
    expect(screen.getByTestId('fork-from-here')).toHaveAttribute('aria-disabled', 'true')
  })

  it('shows an in-flight spinner on the unavailable item while earlier history loads', () => {
    // The dead-click defect: selecting the item pages off-screen at the transcript top, so
    // without a cue HERE the reader perceives nothing happening and clicks again.
    const idle = render(<AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} onFork={vi.fn()} onLoadEarlier={vi.fn()} />)
    openOverflow()
    expect(screen.getByTestId('fork-from-here').querySelector('svg.lucide-split')).toBeInTheDocument()
    expect(screen.getByTestId('fork-from-here').querySelector('svg.lucide-loader-circle')).not.toBeInTheDocument()
    idle.unmount()
    render(<AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} onFork={vi.fn()} onLoadEarlier={vi.fn()} loadingOlder />)
    openOverflow()
    expect(screen.getByTestId('fork-from-here').querySelector('svg.lucide-loader-circle')).toBeInTheDocument()
  })

  it('does not render fork button while streaming', () => {
    const onFork = vi.fn()
    render(<AssistantMessage content="typing…" isStreaming={true} slotRunning={true} onFork={onFork} forkIndex={0} />)
    expect(screen.queryByTitle('Fork conversation from here')).not.toBeInTheDocument()
  })

  // Steer UX: the [STEERING …] ack chip must appear the moment kiro-cli emits the
  // marker — including mid-stream — so the user sees the agent acknowledge the
  // steer live, not only after turn end (never gated on !isStreaming).
  it('renders the Steered ack chip live during streaming (not gated on turn end)', () => {
    render(<AssistantMessage content={'Working on it [STEERING steer-abc123: switching to the job id]'} isStreaming={true} slotRunning={true} />)
    expect(screen.getByText('Steered')).toBeInTheDocument()
  })

  it('keeps the steer\'s note folded behind the chip until the reader opens it', () => {
    render(<AssistantMessage content={'Done. [STEERING steer-abc123: this steer is the only request of the turn, so I treat it as the user request]'} isStreaming={false} slotRunning={false} />)
    expect(screen.getByText('Steered')).toBeInTheDocument()
    // Not shown by default: it can be the model's own reasoning.
    expect(screen.queryByText(/only request of the turn/)).not.toBeInTheDocument()
    const toggle = screen.getByRole('button', { name: /Steered/ })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
  })

  it('never loses a steer\'s outcome: opening the chip shows it, and closing folds it again', () => {
    render(<AssistantMessage content={'Here is the report. [STEERING steer-abc123: Stopped at phase 4 as requested]'} isStreaming={false} slotRunning={false} />)
    expect(screen.queryByText('Stopped at phase 4 as requested')).not.toBeInTheDocument()
    const toggle = screen.getByRole('button', { name: /Steered/ })
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText('Stopped at phase 4 as requested')).toBeInTheDocument()
    fireEvent.click(toggle)
    expect(screen.queryByText('Stopped at phase 4 as requested')).not.toBeInTheDocument()
  })

  it('draws the words of a note a Stop cut on the chip, so the reply is no empty bubble', () => {
    const { rerender } = render(<AssistantMessage content="[STEERING steer-abc: I did not repeat" isStreaming={false} slotRunning={false} />)
    fireEvent.click(screen.getByRole('button', { name: /Steered/ }))
    expect(screen.getByText('I did not repeat')).toBeInTheDocument()
    rerender(<AssistantMessage content="[STEERING steer-abc" isStreaming={false} slotRunning={false} />)
    expect(screen.getByText('Steered')).toBeInTheDocument()
  })

  it.each([true, false])('covers a credential that a steering note stood inside, streaming: %s', isStreaming => {
    render(<AssistantMessage content="Use AKIAIOSF[STEERING steer-1a: ok]ODNN7EXAMPLE." isStreaming={isStreaming} slotRunning={isStreaming} />)
    expect(screen.getByTestId('md').textContent?.trim()).toBe('Use [REDACTED].')
  })

  it('strips the raw [STEERING] marker from the streamed prose', () => {
    const row = render(<AssistantMessage content={'Doing X [STEERING steer-abc: did Y]'} isStreaming={true} slotRunning={true} />)
    expect(screen.getByTestId('md')).not.toHaveTextContent('[STEERING')
    // Nor any part of one that is still arriving, or that a Stop cut.
    for (const [part, isStreaming] of [['[ST', true], ['[STEERING steer-abc: did', true], ['[STEERING steer-abc: did', false]] as const) {
      row.rerender(<AssistantMessage content={`Doing X ${part}`} isStreaming={isStreaming} slotRunning={isStreaming} />)
      expect(screen.getByTestId('md')).toHaveTextContent(/^Doing X$/)
    }
  })

  it('spins and disables the Fork action while its fork is in flight', async () => {
    let resolveFork!: () => void
    const onFork = vi.fn(() => new Promise<void>(res => { resolveFork = res }))
    render(<AssistantMessage content="Hello world" isStreaming={false} slotRunning={false} onFork={onFork} forkIndex={0} />)
    fireEvent.click(screen.getByTitle('Fork conversation from here'))
    const forkItem = screen.getByTitle('Fork conversation from here')
    expect(forkItem).toBeDisabled()
    expect(forkItem.querySelector('svg.lucide-loader-circle')).toBeInTheDocument()
    expect(forkItem.querySelector('svg.lucide-split')).not.toBeInTheDocument()

    await act(async () => { resolveFork(); await Promise.resolve() })
    expect(screen.getByTitle('Fork conversation from here')).not.toBeDisabled()
  })

  describe('capabilities.social_share governance gate', () => {
    // `shareEnabled` is the server's answer from /api/dashboard/config
    // (`social_share_enabled`). The entry is an egress path for agent output
    // (the intent buttons hand the caption to X / LinkedIn in a URL), so a fleet
    // ceiling must be able to withdraw it, and the frontend must never guess.
    const menuProps = { content: 'x'.repeat(80), isStreaming: false, slotRunning: false }

    it('offers Share in the menu only while governance permits it', () => {
      render(<AssistantMessage {...menuProps} onFork={vi.fn()} shareEnabled />)
      openOverflow()
      expect(screen.getByTestId('share-message')).toBeInTheDocument()
      cleanup()
      render(<AssistantMessage {...menuProps} onFork={vi.fn()} shareEnabled={false} />)
      openOverflow()
      // The menu still exists for the unavailable fork item; only Share is gone.
      expect(screen.queryByTestId('share-message')).not.toBeInTheDocument()
      expect(screen.getByTestId('fork-from-here')).toBeInTheDocument()
    })

    it('fails closed: an absent prop hides Share, so a host that forgets the wire cannot leak it', () => {
      render(<AssistantMessage {...menuProps} onFork={vi.fn()} />)
      openOverflow()
      expect(screen.queryByTestId('share-message')).not.toBeInTheDocument()
    })

    it('withdraws the whole trigger when Share was the only item left (loaded window, fork as a row button)', () => {
      // Loaded state keeps fork in the row, so the menu held Share alone; a
      // pinned-off Share would leave a trigger that opens an empty menu.
      render(<AssistantMessage {...menuProps} onFork={vi.fn()} forkIndex={4} shareEnabled={false} />)
      expect(screen.queryByTitle('More actions')).toBeNull()
      // The everyday controls are untouched by the pin.
      expect(screen.getByTitle('Fork conversation from here').tagName).toBe('BUTTON')
      cleanup()
      // …and it returns the moment governance permits again.
      render(<AssistantMessage {...menuProps} onFork={vi.fn()} forkIndex={4} shareEnabled />)
      expect(screen.getAllByTitle('More actions')).toHaveLength(1)
      openOverflow()
      expect(screen.getByTestId('share-message')).toBeInTheDocument()
    })
  })

  describe('fork with history entry', () => {
    const menuProps = { content: 'x'.repeat(80), isStreaming: false, slotRunning: false }
    const stable = { forkIndex: 7, forkMessageId: 'row-42' }

    it('forks with history, naming the direction itself', async () => {
      const onFork = vi.fn()
      render(<AssistantMessage {...menuProps} {...stable} onFork={onFork} forkDirectionChoice />)
      openOverflow()
      await act(async () => { fireEvent.click(screen.getByTestId('fork-with-history')) })
      expect(onFork).toHaveBeenCalledTimes(1)
      expect(onFork).toHaveBeenCalledWith(7, 'row-42', 'head')
    })

    it('leaves the plain entry on its two-argument call when the choice is offered', async () => {
      const onFork = vi.fn()
      render(<AssistantMessage {...menuProps} {...stable} onFork={onFork} forkDirectionChoice />)
      openOverflow()
      await act(async () => { fireEvent.click(screen.getByTestId('fork-from-here')) })
      expect(onFork).toHaveBeenCalledTimes(1)
      expect(onFork).toHaveBeenCalledWith(7, 'row-42')
    })

    it('labels each entry by what the new chat holds and lists the history entry second', () => {
      render(<AssistantMessage {...menuProps} {...stable} onFork={vi.fn()} forkDirectionChoice />)
      openOverflow()
      expect(screen.getByTestId('fork-with-history')).toHaveTextContent('Fork with earlier messages')
      expect(screen.getByTestId('fork-from-here')).toHaveTextContent('Fork with later messages only')
      const order = screen.getAllByRole('menuitem').map(i => i.getAttribute('data-testid')).filter(id => id?.startsWith('fork-'))
      expect(order).toEqual(['fork-from-here', 'fork-with-history'])
    })

    it('draws both entries with the fork icon', () => {
      render(<AssistantMessage {...menuProps} {...stable} onFork={vi.fn()} forkDirectionChoice />)
      openOverflow()
      for (const id of ['fork-from-here', 'fork-with-history']) {
        expect(screen.getByTestId(id).querySelector('svg.lucide-split')).toBeInTheDocument()
      }
    })

    it('holds the later-messages entry on the newest message, where the server would refuse an empty tail', async () => {
      const onFork = vi.fn()
      render(<AssistantMessage {...menuProps} {...stable} onFork={onFork} forkDirectionChoice forkHasLaterMessages={() => false} />)
      openOverflow()
      expect(screen.getByTestId('fork-from-here')).toHaveAttribute('aria-disabled', 'true')
      expect(screen.getByTestId('fork-from-here').firstElementChild).toHaveClass('opacity-50')
      // The reason replaces the hint and stays the entry's accessible description.
      expect(screen.getByTestId('fork-hint')).toHaveTextContent('No messages after this one yet.')
      expect(screen.getByTestId('fork-from-here')).toHaveAttribute('aria-describedby', screen.getByTestId('fork-hint').id)
      fireEvent.click(screen.getByTestId('fork-from-here'))
      expect(onFork).not.toHaveBeenCalled()
      // A fork with history of the newest message still has something to copy.
      expect(screen.getByTestId('fork-with-history')).not.toHaveAttribute('aria-disabled')
      await act(async () => { fireEvent.click(screen.getByTestId('fork-with-history')) })
      expect(onFork).toHaveBeenCalledWith(7, 'row-42', 'head')
    })

    it('reads whether a later message exists each time the menu opens, so an older reply re-enables after a new message', async () => {
      const onFork = vi.fn()
      let later = false
      const forkHasLaterMessages = vi.fn(() => later)
      render(<AssistantMessage {...menuProps} {...stable} onFork={onFork} forkDirectionChoice forkHasLaterMessages={forkHasLaterMessages} />)
      openOverflow()
      expect(screen.getByTestId('fork-from-here')).toHaveAttribute('aria-disabled', 'true')
      expect(forkHasLaterMessages).toHaveBeenCalledWith(7)
      fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' })
      later = true
      openOverflow()
      expect(screen.getByTestId('fork-from-here')).not.toHaveAttribute('aria-disabled')
      expect(screen.getByTestId('fork-hint')).toHaveTextContent('Leaves out this message. Only the ones after it go to a new chat.')
      await act(async () => { fireEvent.click(screen.getByTestId('fork-from-here')) })
      expect(onFork).toHaveBeenCalledWith(7, 'row-42')
    })

    it('keeps a held entry inert while its menu stays open, even after a later message arrives', () => {
      const onFork = vi.fn()
      let later = false
      render(<AssistantMessage {...menuProps} {...stable} onFork={onFork} forkDirectionChoice forkHasLaterMessages={() => later} />)
      openOverflow()
      expect(screen.getByTestId('fork-from-here')).toHaveAttribute('aria-disabled', 'true')
      later = true
      fireEvent.click(screen.getByTestId('fork-from-here'))
      expect(onFork).not.toHaveBeenCalled()
    })

    it('re-checks for a later message on select, so a menu opened before the check changed cannot send an empty tail', () => {
      const onFork = vi.fn()
      let later = true
      render(<AssistantMessage {...menuProps} {...stable} onFork={onFork} forkDirectionChoice forkHasLaterMessages={() => later} />)
      openOverflow()
      expect(screen.getByTestId('fork-from-here')).not.toHaveAttribute('aria-disabled')
      later = false
      fireEvent.click(screen.getByTestId('fork-from-here'))
      expect(onFork).not.toHaveBeenCalled()
    })

    it('keeps the lone plain entry on the newest message, where it forks with history', async () => {
      const onFork = vi.fn()
      render(<AssistantMessage {...menuProps} {...stable} onFork={onFork} forkHasLaterMessages={() => false} />)
      openOverflow()
      expect(screen.getByTestId('fork-from-here')).not.toHaveAttribute('aria-disabled')
      await act(async () => { fireEvent.click(screen.getByTestId('fork-from-here')) })
      expect(onFork).toHaveBeenCalledWith(7, 'row-42')
    })

    it('leaves the menu as it was while the host does not offer the choice', () => {
      render(<AssistantMessage {...menuProps} {...stable} onFork={vi.fn()} />)
      openOverflow()
      // The plain entry forks with history here, so its label says no more than it did.
      expect(screen.getByTestId('fork-from-here')).toHaveTextContent('Fork conversation from here')
      expect(screen.getByTestId('fork-from-here').querySelector('svg.lucide-split')).toBeInTheDocument()
      expect(screen.queryByTestId('fork-with-history')).toBeNull()
    })

    it('offers no direction before the fork point can be resolved, where the plain entry only pages earlier history', () => {
      render(<AssistantMessage {...menuProps} onFork={vi.fn()} onLoadEarlier={vi.fn()} forkDirectionChoice />)
      openOverflow()
      expect(screen.getByTestId('fork-from-here')).toHaveAttribute('aria-disabled', 'true')
      // Its reason line asks for earlier history, so the label does not claim to leave it out yet.
      expect(screen.getByTestId('fork-from-here')).toHaveTextContent('Fork conversation from here')
      expect(screen.queryByTestId('fork-with-history')).toBeNull()
    })

    it('adds no menu for a row that keeps its fork as the row button', () => {
      render(<AssistantMessage {...menuProps} forkIndex={4} onFork={vi.fn()} forkDirectionChoice />)
      expect(screen.queryByTitle('More actions')).toBeNull()
      expect(screen.queryByTestId('fork-with-history')).toBeNull()
    })

    it('adds no fork entry to the menu such a row opens for Share', () => {
      render(<AssistantMessage {...menuProps} forkIndex={4} onFork={vi.fn()} forkDirectionChoice shareEnabled />)
      openOverflow()
      expect(screen.getByTestId('share-message')).toBeInTheDocument()
      expect(screen.queryByTestId('fork-with-history')).toBeNull()
    })

    it('holds both fork entries while a fork is in flight, so a second click cannot start another', async () => {
      let resolveFork!: () => void
      const onFork = vi.fn(() => new Promise<void>(res => { resolveFork = res }))
      render(<AssistantMessage {...menuProps} {...stable} onFork={onFork} forkDirectionChoice />)
      openOverflow()
      expect(screen.getByTestId('fork-with-history-label')).not.toHaveClass('opacity-50')
      fireEvent.click(screen.getByTestId('fork-with-history'))
      expect(onFork).toHaveBeenCalledTimes(1)
      openOverflow()
      expect(screen.getByTestId('fork-with-history').querySelector('svg.lucide-loader-circle')).toBeInTheDocument()
      // The spinner takes the icon's place, so the label keeps its column beside its neighbours.
      expect(screen.getByTestId('fork-with-history').querySelector('svg.lucide-split')).toBeNull()
      expect(screen.getByTestId('fork-with-history-label').querySelectorAll('svg')).toHaveLength(1)
      expect(screen.getByTestId('fork-from-here').querySelector('svg.lucide-loader-circle')).not.toBeInTheDocument()
      expect(screen.getByTestId('fork-with-history')).toHaveAttribute('aria-disabled', 'true')
      // Held reads as held: dimmed, not only aria-disabled (a held item is not Radix-disabled, so it is not dimmed for free).
      expect(screen.getByTestId('fork-with-history-label')).toHaveClass('opacity-50')
      expect(screen.getByTestId('fork-with-history-hint')).toHaveClass('opacity-50')
      expect(screen.getByTestId('fork-from-here')).toHaveAttribute('aria-disabled', 'true')
      // The other entry is held too, so it reads as held as well: dimmed, with no spinner of its own.
      expect(screen.getByTestId('fork-from-here').firstElementChild).toHaveClass('opacity-50')
      expect(screen.getByTestId('fork-hint')).toHaveClass('opacity-50')
      expect(screen.getByTestId('fork-with-history-label')).toHaveTextContent('Forking…')
      expect(screen.getByTestId('fork-hint')).toHaveTextContent('Another fork is starting.')
      expect(screen.getByTestId('fork-from-here')).toHaveTextContent('Fork with later messages only')
      fireEvent.click(screen.getByTestId('fork-with-history'))
      fireEvent.click(screen.getByTestId('fork-from-here'))
      expect(onFork).toHaveBeenCalledTimes(1)
      // The held item keeps the menu open, like the plain entry, so it is the same menu to read again.
      await act(async () => { resolveFork(); await Promise.resolve() })
      expect(screen.getByTestId('fork-with-history')).not.toHaveAttribute('aria-disabled')
      expect(screen.getByTestId('fork-with-history-label')).not.toHaveClass('opacity-50')
      expect(screen.getByTestId('fork-with-history-hint')).not.toHaveClass('opacity-50')
      expect(screen.getByTestId('fork-from-here')).not.toHaveAttribute('aria-disabled')
      expect(screen.getByTestId('fork-from-here').firstElementChild).not.toHaveClass('opacity-50')
      expect(screen.getByTestId('fork-hint')).not.toHaveClass('opacity-50')
    })

    it('holds the entry while a fork started from the plain entry is in flight', async () => {
      let resolveFork!: () => void
      const onFork = vi.fn(() => new Promise<void>(res => { resolveFork = res }))
      render(<AssistantMessage {...menuProps} {...stable} onFork={onFork} forkDirectionChoice />)
      openOverflow()
      fireEvent.click(screen.getByTestId('fork-from-here'))
      expect(onFork).toHaveBeenCalledTimes(1)
      openOverflow()
      expect(screen.getByTestId('fork-from-here').querySelector('svg.lucide-loader-circle')).toBeInTheDocument()
      // The spinner takes the icon's place here too, so both entries' labels stay in one column.
      expect(screen.getByTestId('fork-from-here').querySelector('svg.lucide-split')).toBeNull()
      expect(screen.getByTestId('fork-with-history').querySelector('svg.lucide-loader-circle')).not.toBeInTheDocument()
      expect(screen.getByTestId('fork-with-history')).toHaveAttribute('aria-disabled', 'true')
      expect(screen.getByTestId('fork-from-here')).toHaveTextContent('Forking…')
      expect(screen.getByTestId('fork-with-history-hint')).toHaveTextContent('Another fork is starting.')
      expect(screen.getByTestId('fork-with-history-label')).toHaveTextContent('Fork with earlier messages')
      fireEvent.click(screen.getByTestId('fork-with-history'))
      expect(onFork).toHaveBeenCalledTimes(1)
      await act(async () => { resolveFork(); await Promise.resolve() })
      expect(screen.getByTestId('fork-with-history')).not.toHaveAttribute('aria-disabled')
      expect(screen.getByTestId('fork-from-here')).toHaveTextContent('Fork with later messages only')
      expect(screen.getByTestId('fork-with-history-hint')).toHaveTextContent('Starts a new chat with this message and the ones before it.')
    })

    it('says under each entry what the new chat holds and that this chat is left as it was', () => {
      render(<AssistantMessage {...menuProps} {...stable} onFork={vi.fn()} forkDirectionChoice />)
      openOverflow()
      expect(screen.getByTestId('fork-with-history-hint')).toHaveTextContent('Starts a new chat with this message and the ones before it. This chat is not changed.')
      expect(screen.getByTestId('fork-hint')).toHaveTextContent('Leaves out this message. Only the ones after it go to a new chat. This chat is not changed.')
      // Each line sits inside its own entry and is that entry's accessible description.
      for (const [item, hint] of [['fork-with-history', 'fork-with-history-hint'], ['fork-from-here', 'fork-hint']]) {
        expect(screen.getByTestId(item)).toContainElement(screen.getByTestId(hint))
        expect(screen.getByTestId(item)).toHaveAttribute('aria-describedby', screen.getByTestId(hint).id)
      }
    })

    it('adds no description line while the host does not offer the choice', () => {
      render(<AssistantMessage {...menuProps} {...stable} onFork={vi.fn()} />)
      openOverflow()
      expect(screen.queryByTestId('fork-hint')).toBeNull()
      expect(screen.queryByTestId('fork-with-history-hint')).toBeNull()
      expect(screen.getByTestId('fork-from-here')).not.toHaveAttribute('aria-describedby')
    })

    it('adds no description line before the fork point resolves, where the reason line already explains the entry', () => {
      render(<AssistantMessage {...menuProps} onFork={vi.fn()} onLoadEarlier={vi.fn()} forkDirectionChoice />)
      openOverflow()
      expect(screen.queryByTestId('fork-hint')).toBeNull()
      expect(screen.getByTestId('fork-unavailable-reason')).toBeInTheDocument()
      expect(screen.getByTestId('fork-from-here')).toHaveAttribute('aria-describedby', screen.getByTestId('fork-unavailable-reason').id)
    })

    it('keeps the menu inside a 320 or 390 px viewport and lets both description lines wrap', () => {
      render(<AssistantMessage {...menuProps} {...stable} onFork={vi.fn()} forkDirectionChoice />)
      openOverflow()
      // jsdom has no layout, so the cap is pinned by its class; scripts/capture-18611-fork-menu.mjs
      // measures the menu and both lines in Chromium at 390 and 320 px. The viewport term is what
      // keeps a 320 px screen inside itself, the 20rem term keeps the lines a readable measure.
      expect(screen.getByRole('menu')).toHaveClass('max-w-[min(20rem,calc(100vw_-_1rem))]')
      // A line that can wrap sits under no ancestor that forces one row.
      for (const id of ['fork-hint', 'fork-with-history-hint']) {
        expect(screen.getByTestId(id).closest('.whitespace-nowrap, .truncate')).toBeNull()
      }
    })

    it('still swaps the plain entry\'s icon for the spinner when it is the only fork entry', async () => {
      let resolveFork!: () => void
      const onFork = vi.fn(() => new Promise<void>(res => { resolveFork = res }))
      render(<AssistantMessage {...menuProps} {...stable} onFork={onFork} />)
      openOverflow()
      fireEvent.click(screen.getByTestId('fork-from-here'))
      openOverflow()
      expect(screen.getByTestId('fork-from-here').querySelector('svg.lucide-loader-circle')).toBeInTheDocument()
      expect(screen.getByTestId('fork-from-here').querySelector('svg.lucide-split')).toBeNull()
      await act(async () => { resolveFork(); await Promise.resolve() })
    })
  })

})

describe('action footer on touch devices', () => {
  // The footer is opacity-0 until group-hover, and a touch pointer never
  // hovers — without the hover:none override the actions (copy, speak,
  // regenerate, fork) are permanently invisible on phones. happy-dom does not
  // evaluate media queries, so pin the utility class itself.
  const footer = () => screen.getByTitle(/^Copy as Markdown/).closest('div') as HTMLElement

  it('reveals the footer where the pointer cannot hover', () => {
    render(<AssistantMessage content="Hello world" isStreaming={false} slotRunning={false} />)
    expect(footer().className).toContain('[@media(hover:none)]:opacity-100')
  })

  it('keeps the footer hover-revealed for hover-capable pointers', () => {
    render(<AssistantMessage content="Hello world" isStreaming={false} slotRunning={false} />)
    const cls = footer().className
    expect(cls).toContain('opacity-0')
    expect(cls).toContain('group-hover/msg:opacity-100')
    expect(cls).toContain('group-focus-within/msg:opacity-100')
  })
})

describe('parseOptions', () => {
  it('parses [OPTIONS: a|b|c] multi syntax', () => {
    const { options, multi } = parseOptions('Pick one [OPTIONS: Alpha|Beta|Gamma]')
    expect(options).toEqual(['Alpha', 'Beta', 'Gamma'])
    expect(multi).toBe(true)
  })

  it('parses [OPTION: a|b] single syntax', () => {
    const { options, multi } = parseOptions('Yes or no? [OPTION: Yes|No]')
    expect(options).toEqual(['Yes', 'No'])
    expect(multi).toBe(false)
  })

  it('returns empty options for content without markers', () => {
    const { options } = parseOptions('Just regular content')
    expect(options).toEqual([])
  })

  // A model intermittently substitutes a fullwidth / CJK lookalike for the ASCII
  // `]`. One wrong codepoint used to break the end anchor, so the marker leaked
  // into the message as literal text and the turn lost its pills. Mirrors the
  // backend's MARKER_CLOSERS.
  it.each([
    ['\u3011', 'U+3011 】'],
    ['\uFF3D', 'U+FF3D ］'],
    ['\u3015', 'U+3015 〕'],
  ])('accepts %s (%s) as a closing bracket', (close) => {
    const { options, multi, text } = parseOptions(`Pick one [OPTIONS: Alpha|Beta${close}`)
    expect(options).toEqual(['Alpha', 'Beta'])
    expect(multi).toBe(true)
    expect(text).toBe('Pick one')
  })

  it('does not treat unrelated CJK closing punctuation as a bracket', () => {
    // U+300D 」 and U+3009 〉 are not square-bracket lookalikes — widening the
    // class must not have swept in every CJK closing glyph.
    for (const ch of ['\u300D', '\u3009']) {
      const { options } = parseOptions(`Pick [OPTIONS: A|B${ch}`)
      expect(options).toEqual([])
    }
  })

  it('strips the option marker from parsed text', () => {
    const { text } = parseOptions('Pick [OPTIONS: A|B]')
    expect(text).toBe('Pick')
  })

  // Regression: the model often appends a closing line after the marker (a
  // follow-up question, a note, an auto-inserted comment). The old end-anchored
  // regex failed to match these, so the raw "[OPTION: …]" text rendered with no
  // buttons. Parsing must tolerate trailing content and still surface options.
  it('parses options when a trailing note follows the marker', () => {
    const content = '📋 Plan for: foo\n\nStage 1: do thing\n\n[OPTION: Go | Go All | Cancel]\n\nTwo things I\'d like your call on: (a) clearance? (b) scope?'
    const { options, text } = parseOptions(content)
    expect(options).toEqual(['Go', 'Go All', 'Cancel'])
    expect(text).not.toContain('[OPTION:')
    expect(text).toContain('Two things')
  })

  it('parses options when a diff block follows the marker', () => {
    const content = 'Stage 1\n\n[OPTION: Go | Cancel]\n\n```diff\n--- a\n+++ b\n```'
    const { options, text } = parseOptions(content)
    expect(options).toEqual(['Go', 'Cancel'])
    expect(text).not.toContain('[OPTION:')
    expect(text).toContain('```diff')
  })

  // Regression: the model sometimes appends a stray "(OPTIONS)" (or any "(...)")
  // immediately after the marker — "[OPTIONS: A | B | C](OPTIONS)". That both broke
  // the end anchor (marker leaked unparsed) and formed a valid [label](url) Markdown
  // link, so the whole thing rendered as a purple link instead of buttons. The parser
  // now absorbs a tightly-attached link-close: options are surfaced and the stray
  // "(...)" is stripped from the text.
  it('parses options when a stray markdown-link close follows the marker', () => {
    const { options, multi, text } = parseOptions('Pick one.\n[OPTIONS: Alpha | Beta | Gamma](OPTIONS)')
    expect(options).toEqual(['Alpha', 'Beta', 'Gamma'])
    expect(multi).toBe(true)
    expect(text).not.toContain('[OPTIONS:')
    expect(text).not.toContain('(OPTIONS)')
  })

  // The "(" must abut the "]": a spaced "] (note)" is NOT a link close, so the anchor
  // fails and the marker is left unparsed — preserving the deliberate trailing-note case.
  it('does NOT treat a spaced parenthetical after the marker as a link close', () => {
    const { options } = parseOptions('[OPTIONS: A | B] (see note)')
    expect(options).toEqual([])
  })

  it('takes the last marker for options and strips ALL markers from text', () => {
    const { options, text } = parseOptions('[OPTION: A | B]\nlater\n[OPTION: Go | Go All | Cancel]')
    expect(options).toEqual(['Go', 'Go All', 'Cancel'])
    // earlier markers must NOT leak as raw syntax; surrounding prose is preserved
    expect(text).not.toContain('[OPTION:')
    expect(text).toContain('later')
  })

  // A label may itself contain `]`. The block terminates at the last `]` that ends the
  // line, so "[OPTIONS: Alpha ] | Bravo ] | Charlie ]]" yields three labels each ending
  // in `]`. Regression: the old first-`]` regex truncated the block to just "Alpha" and
  // leaked "| Bravo ] | Charlie ]]" into the rendered text.
  it('allows `]` inside option labels (terminates at the line-final bracket)', () => {
    const { options, text } = parseOptions('Here are pills:\n[OPTIONS: Alpha ] | Bravo ] | Charlie ]]')
    expect(options).toEqual(['Alpha ]', 'Bravo ]', 'Charlie ]'])
    expect(text).toBe('Here are pills:')
    expect(text).not.toContain('[OPTIONS:')
  })

  // ReDoS guard: untrusted model output with thousands of unterminated `[OPTIONS:`
  // prefixes must not drive quadratic backtracking in the synchronous render path.
  //
  // Asserted STRUCTURALLY, on the pattern itself, because no timing assertion can
  // work here. This file installs fake timers for every test in `beforeEach`, and
  // vitest's default `toFake` covers the whole clock surface: MEASURED under it,
  // `Date.now()`, `performance.now()` AND `process.hrtime.bigint()` all report a
  // delta of exactly 0 across a 20M-iteration spin. So the original
  // `expect(Date.now() - start).toBeLessThan(500)` could not fail — it passed
  // even against a catastrophically backtracking pattern — and swapping in either
  // other clock does not fix it.
  //
  // A duration budget would be the wrong shape anyway: a backtracking regex is
  // synchronous, so vitest's per-test timeout cannot interrupt it and a regression
  // surfaces as a WEDGED WORKER rather than a failure. MEASURED: substituting a
  // nested-quantifier body `(?:[^\n]+)+` for the tempered one takes this file from
  // 29s to 357s with `tests 0ms`, and 300s standalone without finishing.
  //
  // What makes the pattern linear is the TEMPERED body: each alternative excludes
  // the delimiter that starts a fresh marker, so a failed match cannot re-partition
  // the same run. Pinning that shape catches the regression the timing check was
  // reaching for, deterministically and in microseconds. The behavioural half — an
  // adversarial input still parses to no options — is asserted directly below.
  it('does not catastrophically backtrack on adversarial `[OPTIONS:` input', () => {
    const src = OPTION_MARKER_PATTERN_SOURCE
    // The label body: tempered alternation, NOT a nested quantifier. Spelled with
    // `\uXXXX` escapes because that is how the SOURCE spells the closer class —
    // `.source` is the literal pattern text, so a literal `】` here would not match.
    const O = ['\\[', '\\u3010', '\\uFF3B', '\\u3014'] // openers `[ 【 ［ 〔`
    const CL = ['\\]', '\\u3011', '\\uFF3D', '\\u3015'] // closers `] 】 ］ 〕`, paired positionally
    const C = CL.join('')
    const B = `[${O.slice(1).join('')}${C}` // every bracket, as the negated classes spell it
    const CONT = `[ \\t]*[|,]|[${C}]`
    // The alternatives are mutually exclusive at every position. The pair forms
    // and the continuation form are each other's negation on what FOLLOWS the
    // closer, so no span of input ever has two parses — that disjointness is what
    // the linearity rests on, so it is pinned here character for character. EVERY
    // opener carries `(?!OPTIONS?:)`: that is what keeps a nested head out of
    // a label, and dropping it from a pair form is a widening, not a tidy-up.
    //
    // Note what is NOT here: whether a candidate's terminating closer is really its
    // own. That is bracket balance, which no pattern decides at unbounded depth, so
    // `labelsHaveUnmatchedOpener` decides it and the pattern is module-private to stop the
    // two being applied separately. Pinning the pattern's shape is still worth it:
    // this is the half that has to stay linear.
    // One matched-pair alternative PER opener/closer pair, each closing on its own
    // pair's closer only; then the bare-opener form over the whole opener class.
    // Every negated class excludes EVERY bracket (all four openers and all four
    // closers), so an opener is never also an ordinary character and a failed
    // pair attempt scans at most to the next bracket.
    const pairs = O.map((o, i) => `${o}(?!OPTIONS?:)[^${B}\\n]*${CL[i]}(?!${CONT})`).join('|')
    // The bare-opener alternative is a character class of every opener; inside a
    // class the leading `[` is literal, so its members are spelled without the `\`.
    const openerClass = `[[${O.slice(1).join('')}]`
    expect(src).toContain(
      `(?:${pairs}|${openerClass}(?!OPTIONS?:)|[${C}](?=${CONT})|[^${B}\\n])*`,
    )
    // No `(x+)+` / `(x*)*` anywhere: that is the shape that backtracks
    // exponentially, and it is what the tempered body above replaced.
    expect(src).not.toMatch(/\([^)]*[+*]\)[+*]/)
    // And the parse itself still terminates and yields nothing for 20k
    // unterminated prefixes. Under the tempered body this returns in ~2ms; under
    // a backtracking one it would never return, which is a wedge the reviewer
    // reads in the log rather than an assertion failure — hence the shape checks
    // above, which fail first and cheaply.
    expect(parseOptions('[OPTIONS:'.repeat(20000)).options).toEqual([])
  })

  it('shows "Copy link to message" button when messageTs and slotKey are provided', () => {
    render(<AssistantMessage content="Hello" isStreaming={false} slotRunning={false} messageTs="2025-05-13T14:00:00.000Z" slotKey="chat-1" slotTitle="My Chat" />)
    expect(screen.getByTitle('Copy link to message')).toBeInTheDocument()
  })

  it('hides "Copy link to message" button when messageTs is not provided', () => {
    render(<AssistantMessage content="Hello" isStreaming={false} slotRunning={false} slotKey="chat-1" />)
    expect(screen.queryByTitle('Copy link to message')).not.toBeInTheDocument()
  })

  it('hides "Copy link to message" button when slotKey is not provided', () => {
    render(<AssistantMessage content="Hello" isStreaming={false} slotRunning={false} messageTs="2025-05-13T14:00:00.000Z" />)
    expect(screen.queryByTitle('Copy link to message')).not.toBeInTheDocument()
  })

  it('calls copySessionLink with correct args on link button click', async () => {
    render(<AssistantMessage content="Hello" isStreaming={false} slotRunning={false} messageTs="2025-05-13T14:00:00.000Z" slotKey="chat-1" slotTitle="My Chat" mode="chat" />)
    await act(async () => { fireEvent.click(screen.getByTitle('Copy link to message')) })
    expect(copySessionLink).toHaveBeenCalledWith('chat-1', 'My Chat', '2025-05-13T14:00:00.000Z', 'chat')
  })

  it('copy strips the keep-visible marker so pastes carry no literal control tag (#7948)', async () => {
    // The marker renders as nothing (HTML comment), so the copied text must
    // not resurface it — copy is the primary action on the substantive
    // deliverables this marker targets. Marker-specific strip (not a
    // whole-comment strip): copy preserves message fidelity and has no
    // fence-protection pass, so comments inside fenced code must survive.
    render(<AssistantMessage content={'Substantive report body\n\n<!-- keep-visible -->'} isStreaming={false} slotRunning={false} />)
    await act(async () => { fireEvent.click(screen.getByTitle(/^Copy as Markdown/)) })
    expect(copyToClipboard).toHaveBeenCalledWith('Substantive report body')
  })

  it('does not show "Copy link to message" while streaming', () => {
    render(<AssistantMessage content="typing" isStreaming={true} slotRunning={true} messageTs="2025-05-13T14:00:00.000Z" slotKey="chat-1" />)
    expect(screen.queryByTitle('Copy link to message')).not.toBeInTheDocument()
  })
})

describe('raw/rendered toggle is icon-only', () => {
  it('carries no visible label; the title names the view a click will show and aria-pressed the current one', () => {
    render(<AssistantMessage content={'x'.repeat(40)} isStreaming={false} slotRunning={false} />)
    const toggle = screen.getByTestId('toggle-raw-view')
    // Every other row action is a bare 14px glyph; a text label here was the
    // one control that broke the row's rhythm.
    expect(toggle.textContent).toBe('')
    expect(toggle.querySelector('svg')).not.toBeNull()
    expect(toggle).toHaveAttribute('aria-pressed', 'false')
    expect(toggle).toHaveAttribute('title', 'Show raw markdown')
    expect(toggle).toHaveAttribute('aria-label', 'Switch to raw markdown view')
    const renderedGlyph = toggle.querySelector('svg')!.getAttribute('class')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-pressed', 'true')
    expect(toggle).toHaveAttribute('title', 'Rendered view')
    expect(toggle).toHaveAttribute('aria-label', 'Switch to rendered view')
    expect(toggle.textContent).toBe('')
    // The glyph flips with the state, the same way Pin becomes PinOff.
    expect(toggle.querySelector('svg')!.getAttribute('class')).not.toBe(renderedGlyph)
  })
})

describe('raw view holds the bubble at its rendered height', () => {
  it('freezes the bubble height on entering raw view so the footer row does not move, and releases it on the way back', () => {
    render(<AssistantMessage content={'# Title\n\n- one\n- two\n\n' + 'x'.repeat(40)} isStreaming={false} slotRunning={false} />)
    const bubble = screen.getByTestId('message-bubble')
    // happy-dom has no layout; stand in for the rendered view's measured height.
    bubble.getBoundingClientRect = () => ({ height: 137.5, width: 600, top: 0, left: 0, bottom: 137.5, right: 600, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect
    expect(bubble.style.height).toBe('')
    fireEvent.click(screen.getByTestId('toggle-raw-view'))
    // Raw markdown wraps differently from its rendering; pinning the box to the
    // rendered height keeps the action row (and the toggle under the pointer)
    // exactly where it was, and the source scrolls inside the box instead.
    expect(bubble.style.height).toBe('137.5px')
    expect(bubble.style.overflowY).toBe('auto')
    fireEvent.click(screen.getByTestId('toggle-raw-view'))
    expect(bubble.style.height).toBe('')
    expect(bubble.style.overflowY).toBe('')
  })

  it('releases the pin on a viewport resize and on a content change, but not before', () => {
    const rect = () => ({ height: 137.5, width: 600, top: 0, left: 0, bottom: 137.5, right: 600, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect
    const { rerender } = render(<AssistantMessage content={'# Title\n\n' + 'x'.repeat(40)} isStreaming={false} slotRunning={false} />)
    const bubble = screen.getByTestId('message-bubble')
    bubble.getBoundingClientRect = rect
    fireEvent.click(screen.getByTestId('toggle-raw-view'))
    expect(bubble.style.height).toBe('137.5px')
    // A re-render with the same content keeps the pin: the snapshot is still valid.
    rerender(<AssistantMessage content={'# Title\n\n' + 'x'.repeat(40)} isStreaming={false} slotRunning={false} />)
    expect(bubble.style.height).toBe('137.5px')
    // The viewport re-wraps everything, so the snapshot is stale: let go, stay in raw view.
    act(() => { window.dispatchEvent(new Event('resize')) })
    expect(bubble.style.height).toBe('')
    expect(screen.getByTestId('toggle-raw-view')).toHaveAttribute('aria-pressed', 'true')
    // Pin again, then swap the content (a variant switch): same release.
    fireEvent.click(screen.getByTestId('toggle-raw-view'))
    fireEvent.click(screen.getByTestId('toggle-raw-view'))
    expect(bubble.style.height).toBe('137.5px')
    rerender(<AssistantMessage content={'# Other\n\n' + 'y'.repeat(40)} isStreaming={false} slotRunning={false} />)
    expect(bubble.style.height).toBe('')
  })

  it('does not pin a height it could not measure', () => {
    render(<AssistantMessage content={'x'.repeat(40)} isStreaming={false} slotRunning={false} />)
    const bubble = screen.getByTestId('message-bubble')
    // The rect is 0-high with no layout engine: nothing to hold, so no clamp.
    fireEvent.click(screen.getByTestId('toggle-raw-view'))
    expect(bubble.style.height).toBe('')
  })
})

describe('turn stats footer (elapsed time + credits)', () => {
  it('renders elapsed and credits on a completed turn', () => {
    render(<AssistantMessage content="done" isStreaming={false} slotRunning={false} turnStats={{ elapsed_ms: 84_000, credits: 2.5 }} />)
    const stats = screen.getByTestId('turn-stats')
    expect(stats).toHaveTextContent('1m 24s')
    expect(stats).toHaveTextContent('2.50 credits')
  })

  it('does not add More actions merely to show turn stats', () => {
    render(<AssistantMessage content="done" isStreaming={false} slotRunning={false} turnStats={{ elapsed_ms: 84_000, credits: 2.5 }} />)
    expect(screen.getByTestId('turn-stats')).toBeVisible()
    expect(screen.queryByTitle('More actions')).not.toBeInTheDocument()
  })

  it('puts the billed amount before the elapsed time', () => {
    render(<AssistantMessage content="done" isStreaming={false} slotRunning={false} turnStats={{ elapsed_ms: 84_000, credits: 2.5 }} />)
    // Collapse whitespace: the cost must read first, elapsed second.
    const text = screen.getByTestId('turn-stats').textContent!.replace(/\s+/g, ' ').trim()
    expect(text).toMatch(/^2\.50 credits ·\s*1m 24s$/)
  })

  it('puts the dollar cost before the elapsed time too', () => {
    render(<AssistantMessage content="done" isStreaming={false} slotRunning={false} turnStats={{ elapsed_ms: 8_400, cost_usd: 0.0231 }} />)
    const text = screen.getByTestId('turn-stats').textContent!.replace(/\s+/g, ' ').trim()
    expect(text).toMatch(/^\$0\.02 ·\s*8\.4s$/)
  })

  it('formats a sub-cent dollar cost with the shared cost floor', () => {
    render(<AssistantMessage content="done" isStreaming={false} slotRunning={false} turnStats={{ elapsed_ms: 8_400, cost_usd: 0.003 }} />)
    const text = screen.getByTestId('turn-stats').textContent!.replace(/\s+/g, ' ').trim()
    expect(text).toMatch(/^<\$0\.01 ·\s*8\.4s$/)
  })

  it('renders the credits word from the active language', async () => {
    const previous = i18next.language
    await i18next.changeLanguage('fr')
    try {
      render(<AssistantMessage content="done" isStreaming={false} slotRunning={false} turnStats={{ elapsed_ms: 84_000, credits: 2.5 }} />)
      expect(screen.getByTestId('turn-stats')).toHaveTextContent('crédits')
      expect(screen.getByTestId('turn-stats')).not.toHaveTextContent(/\bcredits\b/)
    } finally {
      await i18next.changeLanguage(previous)
    }
  })

  it('renders cost_usd when the provider bills in dollars (no credits)', () => {
    render(<AssistantMessage content="done" isStreaming={false} slotRunning={false} turnStats={{ elapsed_ms: 8_400, cost_usd: 0.0231 }} />)
    const stats = screen.getByTestId('turn-stats')
    expect(stats).toHaveTextContent('8.4s')
    expect(stats).toHaveTextContent('$0.02')
    expect(stats).not.toHaveTextContent('credits')
  })

  it('renders elapsed alone when nothing was billed', () => {
    render(<AssistantMessage content="done" isStreaming={false} slotRunning={false} turnStats={{ elapsed_ms: 42_000 }} />)
    const stats = screen.getByTestId('turn-stats')
    expect(stats).toHaveTextContent('42s')
    expect(stats).not.toHaveTextContent('credits')
    expect(stats).not.toHaveTextContent('$')
  })

  it('leads with the served model when the backend resolved one', () => {
    render(<AssistantMessage content="done" isStreaming={false} slotRunning={false} turnStats={{ elapsed_ms: 84_000, credits: 2.5, model: 'claude-sonnet-4.6' }} />)
    const text = screen.getByTestId('turn-stats').textContent!.replace(/\s+/g, ' ').trim()
    expect(text).toMatch(/^claude-sonnet-4\.6 ·\s*2\.50 credits ·\s*1m 24s$/)
  })

  it('trims routing prefixes from the inline model label but keeps the full id in the tooltip', () => {
    render(<AssistantMessage content="done" isStreaming={false} slotRunning={false} turnStats={{ elapsed_ms: 8_400, credits: 1.2, model: 'global.anthropic.claude-opus-4-8[1m]' }} />)
    expect(screen.getByTestId('turn-model')).toHaveTextContent('claude-opus-4-8[1m]')
    expect(screen.getByTestId('turn-model')).not.toHaveTextContent('global.anthropic')
    expect(screen.getByTestId('turn-stats').title).toContain('global.anthropic.claude-opus-4-8[1m]')
  })

  it('shows a "Cache rebuilt" marker with its reason only on a turn the gateway marked', () => {
    render(<AssistantMessage content="done" isStreaming={false} slotRunning={false} turnStats={{ elapsed_ms: 84_000, credits: 2.5, cache: 'rewrite' }} />)
    const chip = screen.getByTestId('turn-cache-rewrite')
    const hint = 'This reply stored the whole conversation again and cost more than usual.'
    expect(chip).toHaveTextContent('Cache rebuilt')
    // The reason sits on the app's info tip, which a keyboard can reach: closed,
    // the hint is its title; focus opens it and attaches the hint as its
    // description.
    const tip = within(chip).getByRole('button', { name: 'More information' })
    expect(tip).toHaveAttribute('title', hint)
    act(() => { tip.focus() })
    expect(tip).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByRole('tooltip')).toHaveTextContent(hint)
    // Open, the glyph's own title is gone, so the nearest title at or above it
    // is what a hovering browser shows. It must be empty, or the footer's
    // summary appears as a second tooltip beside the bubble.
    expect(tip.closest('[title]')).toHaveAttribute('title', '')
    // Footer text, not a pill.
    expect(chip.className).not.toMatch(/\bborder\b|\brounded-full\b/)
    // The marker trails the elapsed time after the footer's own separator, and
    // leaves the billed amount where it was.
    expect(screen.getByTestId('turn-stats').textContent!.replace(/\s+/g, ' ').trim()).toMatch(/^2\.50 credits ·\s*1m 24s\s*·\s*Cache rebuilt$/)
  })

  it('words an inferred rebuild as likely and says it is an estimate', () => {
    render(<AssistantMessage content="done" isStreaming={false} slotRunning={false} turnStats={{ elapsed_ms: 84_000, credits: 2.5, cache: 'likely' }} />)
    const chip = screen.getByTestId('turn-cache-likely')
    expect(chip).toHaveTextContent('Cache likely rebuilt')
    expect(screen.queryByTestId('turn-cache-rewrite')).not.toBeInTheDocument()
    const tip = within(chip).getByRole('button', { name: 'More information' })
    expect(tip.getAttribute('title')).toMatch(/likely stored again/)
    expect(tip.getAttribute('title')).toMatch(/estimate/)
    expect(chip.className).not.toMatch(/\bborder\b|\brounded-full\b/)
    expect(screen.getByTestId('turn-stats').textContent!.replace(/\s+/g, ' ').trim()).toMatch(/^2\.50 credits ·\s*1m 24s\s*·\s*Cache likely rebuilt$/)
  })

  it('draws no cache chip when the key is absent or holds another value', () => {
    const { rerender } = render(<AssistantMessage content="done" isStreaming={false} slotRunning={false} turnStats={{ elapsed_ms: 84_000, credits: 2.5 }} />)
    expect(screen.queryByTestId('turn-cache-rewrite')).not.toBeInTheDocument()
    rerender(<AssistantMessage content="done" isStreaming={false} slotRunning={false} turnStats={{ elapsed_ms: 84_000, credits: 2.5, cache: 'warm' as never }} />)
    expect(screen.queryByTestId('turn-cache-rewrite')).not.toBeInTheDocument()
  })

  it('omits the model chip when the backend did not resolve one', () => {
    render(<AssistantMessage content="done" isStreaming={false} slotRunning={false} turnStats={{ elapsed_ms: 42_000, credits: 1.0 }} />)
    expect(screen.queryByTestId('turn-model')).not.toBeInTheDocument()
  })

  // An Auto turn arrives as the literal `auto`, not a model id, because Auto's
  // per-turn choice is not disclosed on the wire. It still renders: a blank
  // chip there is indistinguishable from a turn with no measurement at all,
  // which is exactly the reading this chip exists to prevent.
  it('shows the bare auto sentinel for a turn the backend routed itself', () => {
    render(<AssistantMessage content="done" isStreaming={false} slotRunning={false} turnStats={{ elapsed_ms: 6_100, credits: 0.64, model: 'auto' }} />)
    expect(screen.getByTestId('turn-model')).toHaveTextContent('auto')
    const text = screen.getByTestId('turn-stats').textContent!.replace(/\s+/g, ' ').trim()
    expect(text).toMatch(/^auto ·\s*0\.64 credits ·\s*6\.1s$/)
  })

  // The tooltip is four whole-sentence catalog keys, one per combination of the
  // two optional clauses. Nothing else asserts the `title`, so without these a
  // wrong key or a dropped clause would render silently and every visible-text
  // assertion above would still pass.
  it('spells the whole sentence in the tooltip for each billing combination', () => {
    const title = (stats: { elapsed_ms: number; credits?: number; cost_usd?: number }) => {
      const { unmount } = render(<AssistantMessage content="done" isStreaming={false} slotRunning={false} turnStats={stats} />)
      const value = screen.getByTestId('turn-stats').getAttribute('title')
      unmount()
      return value
    }
    expect(title({ elapsed_ms: 42_000 })).toBe('Turn took 42s')
    expect(title({ elapsed_ms: 84_000, credits: 2.5 })).toBe('Turn took 1m 24s and used 2.50 credits')
    expect(title({ elapsed_ms: 8_400, cost_usd: 0.0231 })).toBe('Turn took 8.4s ($0.0231 API cost)')
    expect(title({ elapsed_ms: 84_000, credits: 2.5, cost_usd: 0.0231 }))
      .toBe('Turn took 1m 24s and used 2.50 credits ($0.0231 API cost)')
  })

  it('hidden while streaming', () => {
    render(<AssistantMessage content="typing…" isStreaming={true} slotRunning={true} turnStats={{ elapsed_ms: 5_000, credits: 1 }} />)
    expect(screen.queryByTestId('turn-stats')).not.toBeInTheDocument()
  })

  it('hidden when showFooter is false (mid-turn assistant segment)', () => {
    render(<AssistantMessage content="segment" isStreaming={false} slotRunning={false} showFooter={false} turnStats={{ elapsed_ms: 5_000, credits: 1 }} />)
    expect(screen.queryByTestId('turn-stats')).not.toBeInTheDocument()
  })

  it('hidden without turnStats (old messages persisted before the feature)', () => {
    render(<AssistantMessage content="old" isStreaming={false} slotRunning={false} />)
    expect(screen.queryByTestId('turn-stats')).not.toBeInTheDocument()
  })

  it('fmtTurnElapsed formats sub-10s, sub-minute, and minutes', () => {
    expect(fmtTurnElapsed(3_450)).toBe('3.5s')
    expect(fmtTurnElapsed(42_400)).toBe('42s')
    expect(fmtTurnElapsed(154_000)).toBe('2m 34s')
    // Second-remainder that rounds up to 60 must roll into the next minute,
    // never render the invalid "1m 60s".
    expect(fmtTurnElapsed(119_600)).toBe('2m 0s')
    expect(fmtTurnElapsed(179_600)).toBe('3m 0s')
    // #19930: past an hour a turn reads the same as a subagent run.
    expect(fmtTurnElapsed(4_031_000)).toBe('1h 7m 11s')
  })

  it('fmtCredits trims to 2 decimals under 10, 1 above', () => {
    expect(fmtCredits(0.25)).toBe('0.25')
    expect(fmtCredits(12.53)).toBe('12.5')
  })

  it('fmtTurnModel drops region/vendor routing prefixes and keeps unknown shapes intact', () => {
    expect(fmtTurnModel('global.anthropic.claude-opus-4-8[1m]')).toBe('claude-opus-4-8[1m]')
    expect(fmtTurnModel('us.anthropic.claude-sonnet-4-6')).toBe('claude-sonnet-4-6')
    expect(fmtTurnModel('anthropic.claude-haiku-4-5')).toBe('claude-haiku-4-5')
    expect(fmtTurnModel('claude-sonnet-4.6')).toBe('claude-sonnet-4.6')
    expect(fmtTurnModel('gpt-5.6-luna')).toBe('gpt-5.6-luna')
    // The Auto sentinel is passed through verbatim — the trimmer must not
    // mistake it for a vendor-prefixed id and leave an empty label behind.
    expect(fmtTurnModel('auto')).toBe('auto')
  })
})

describe('action footer touch sizing', () => {
  // happy-dom does not evaluate media queries, so the hover-none utility
  // classes themselves are pinned, the same way the footer reveal is.
  it('enlarges the actions to 36x32 cells, flush against each other, where the pointer cannot hover', () => {
    render(<AssistantMessage content="Hi" isStreaming={false} slotRunning={false} onRegenerate={() => {}} />)
    const footer = screen.getByTitle('Regenerate').parentElement!
    // Fixed 36x32 cells with the glyph centred, not padding: padding-and-gap put
    // 28px of air between glyphs and the row wrapped on a 390px phone.
    expect(footer.className).toContain('[@media(hover:none)]:[&_button]:h-8')
    expect(footer.className).toContain('[@media(hover:none)]:[&_button]:w-9')
    expect(footer.className).toContain('[&_button]:p-0')
    expect(footer.className).toContain('gap-x-0')
    expect(footer.className).not.toContain('[&_button]:p-3')
    expect(footer.className).toContain('[@media(hover:none)]:[&_svg]:h-4')
    expect(footer.className).toContain('[@media(hover:none)]:[&_svg]:w-4')
    // With timestamps off the row opens with a button. It starts ON the column:
    // the footer sits in an overflow-hidden `.chat-message-body`, so a cell
    // pulled start-side of the column (`-ms-2.5` here, `-ms-[7px]` on pointer)
    // loses that much of its hover paint.
    expect(footer.className).not.toMatch(/first-child\]:-m/)
    // A grown row can still exceed a phone's width, so it must wrap rather than
    // crush the timestamp and clip the trailing actions.
    expect(footer.className).toContain('[@media(hover:none)]:flex-wrap')
  })

  it('lays the pointer row out as flush 28px cells with a whole-cell hover', () => {
    render(<AssistantMessage content="Hi" isStreaming={false} slotRunning={false} onRegenerate={() => {}} />)
    const footer = screen.getByTitle('Regenerate').parentElement!
    expect(footer.className).toContain('[&_button]:h-7')
    expect(footer.className).toContain('[&_button]:w-7')
    expect(footer.className).toContain('[&_button:hover]:bg-bg-hover')
    // The leading cell starts on the column, so its whole hover paint is inside
    // the clipping `.chat-message-body` with both start corners rounded.
    expect(footer.className).not.toMatch(/first-child\]:-m/)
    // Column gap is zero on every pointer; only the wrap gap survives.
    expect(footer.className).toContain('gap-y-1')
    expect(footer.className).not.toMatch(/(^|\s)gap-1(\s|$)/)
  })
})

describe('pin toggle a11y state', () => {
  // The pin toggle is a stateful control: assistive tech needs its on/off
  // state via aria-pressed, not only the title/aria-label text swap.
  it('exposes aria-pressed on the pin toggle reflecting the pinned prop', () => {
    const { rerender } = render(
      <AssistantMessage content="Hi" isStreaming={false} slotRunning={false} messageTs="ts-pin" onTogglePin={() => {}} />
    )
    expect(screen.getByTitle('Pin message')).toHaveAttribute('aria-pressed', 'false')

    rerender(
      <AssistantMessage content="Hi" isStreaming={false} slotRunning={false} messageTs="ts-pin" pinned onTogglePin={() => {}} />
    )
    expect(screen.getByTitle('Unpin message')).toHaveAttribute('aria-pressed', 'true')
  })
})

/**
 * #7819 — the selection toolbar used to be gated on `!isStreaming`, so Quote /
 * Ask about this / Copy were unavailable for the minutes a reply takes to
 * arrive. Nothing about the actions needs the turn to be over: `SelectionToolbar`
 * snapshots the selected text and rect at selection time and its click handler
 * reads those snapshots, so a mid-stream re-render cannot hand an action stale
 * or empty content.
 *
 * These drive the real desktop path — a DOM range plus `mouseup`, which the
 * toolbar debounces by 50ms — rather than the `externalSelection` shortcut, so
 * the gate under test is the one the reader actually goes through.
 */
describe('AssistantMessage selection toolbar while streaming (#7819)', () => {
  beforeEach(() => {
    // happy-dom implements no range geometry, and the toolbar positions itself
    // from `getBoundingClientRect`. Same shim the sibling selection suites use.
    if (!Range.prototype.getBoundingClientRect) {
      Range.prototype.getBoundingClientRect = () => new DOMRect(10, 10, 100, 20)
    }
  })
  afterEach(() => { window.getSelection()?.removeAllRanges() })

  /** Select the whole of `node`'s text, then fire the mouseup the toolbar listens for. */
  function selectAllOf(node: Node, target: Element) {
    const range = document.createRange()
    range.selectNodeContents(node)
    const sel = window.getSelection()!
    sel.removeAllRanges()
    sel.addRange(range)
    act(() => {
      target.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, clientX: 40, clientY: 30 }))
    })
    act(() => { vi.advanceTimersByTime(60) })
  }

  it('offers Quote / Ask about this / Copy on a selection made mid-stream', () => {
    render(
      <AssistantMessage content="a partial answer" isStreaming={true} slotRunning={true}
        onQuote={() => {}} onAsk={() => {}} />
    )
    const md = screen.getByTestId('md')
    selectAllOf(md, md)

    expect(screen.getByRole('button', { name: 'Quote' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ask about this' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Copy' })).toBeInTheDocument()
  })

  it('hands Quote the text that was selected, not a live range', () => {
    const onQuote = vi.fn()
    render(
      <AssistantMessage content="quote me while streaming" isStreaming={true} slotRunning={true}
        onQuote={onQuote} onAsk={() => {}} />
    )
    const md = screen.getByTestId('md')
    selectAllOf(md, md)

    act(() => { screen.getByRole('button', { name: 'Quote' }).click() })
    expect(onQuote).toHaveBeenCalledWith('quote me while streaming', expect.anything())
  })

  // Scope pin: only the toolbar's gate was lifted. The end-of-turn summaries have
  // no partial form to show, so they must stay suppressed mid-stream — otherwise a
  // future edit could drop all four `!isStreaming` gates and still look correct.
  it('leaves the end-of-turn summaries suppressed while streaming', () => {
    render(
      <AssistantMessage content="still going" isStreaming={true} slotRunning={true}
        onQuote={() => {}} onAsk={() => {}} turnStats={{ elapsed_ms: 84_000, credits: 2.5 }} />
    )
    const md = screen.getByTestId('md')
    selectAllOf(md, md)

    expect(screen.getByRole('button', { name: 'Copy' })).toBeInTheDocument()
    expect(screen.queryByTestId('turn-stats')).not.toBeInTheDocument()
  })
})
