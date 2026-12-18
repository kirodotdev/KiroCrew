/**
 * Overlays that answer Escape from their own listener answer it through the
 * Escape stack (issue #25202). The snip overlay and the file-drop overlay
 * each used to close from a window BUBBLE listener, which runs after the
 * stack's document capture listener: with a lower layer open (the sidebar
 * flyout, a list menu), one Escape closed that layer and left the overlay open. Now the overlay is the newest layer, so one
 * Escape closes only it, and the next one reaches the layer below.
 * The update-found prompt, the first-run chapters and the About page's update
 * confirm have their cases beside the mocks they need.
 */
import { describe, it, expect, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import SnipOverlay from '../components/SnipOverlay'
import ChatDropOverlay, { useChatFileDrop } from '../components/ChatDropOverlay'

/** A lower layer, as the sidebar flyout or a list menu registers one. It is
 *  rendered as the overlay's earlier sibling, so it registers first, as a
 *  layer open before the overlay. */
function Below({ log, priority }: { log: string[]; priority: number }) {
  useEscapeLayer(true, () => { log.push('below'); return 'take' }, priority)
  return null
}

const LOWER = [
  { name: 'flyout', priority: ESCAPE_PRIORITY.flyout },
  { name: 'list menu', priority: ESCAPE_PRIORITY.menu },
]

const press = (target: Element = document.activeElement ?? document.body) =>
  act(async () => { fireEvent.keyDown(target, { key: 'Escape' }) })

const frame = { width: 400, height: 200, toDataURL: () => 'data:image/png;base64,AAAA' } as unknown as HTMLCanvasElement

function fileTransfer(): DataTransfer {
  const file = new File(['hello'], 'hello.txt', { type: 'text/plain' })
  return {
    types: ['Files'],
    items: [{ kind: 'file', type: file.type, getAsFile: () => file }],
    files: [file],
    dropEffect: 'none',
  } as unknown as DataTransfer
}

function DropHarness() {
  const { active, dropTargetProps } = useChatFileDrop(() => {})
  return <div data-testid="drop-target" {...dropTargetProps}><ChatDropOverlay active={active} /></div>
}

describe('one Escape closes only the top overlay', () => {
  it.each(LOWER)('the snip overlay cancels, and the $name below does not hear that press', async ({ priority }) => {
    const log: string[] = []
    const onCancel = vi.fn()
    render(<><Below log={log} priority={priority} /><SnipOverlay frame={frame} onComplete={() => {}} onCancel={onCancel} /></>)

    await press()
    expect(onCancel).toHaveBeenCalledTimes(1)
    expect(log).toEqual([])
  })

  it('the snip overlay leaves a press from inside another dialog in front to that dialog', async () => {
    const onCancel = vi.fn()
    const foreign = vi.fn()
    render(
      <>
        <SnipOverlay frame={frame} onComplete={() => {}} onCancel={onCancel} />
        {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- test harness listener only */}
        <div role="dialog" aria-label="foreign" onKeyDown={e => { if (e.key === 'Escape') foreign() }}>
          <input aria-label="foreign field" />
        </div>
      </>,
    )
    await press(screen.getByRole('textbox', { name: 'foreign field' }))
    expect(foreign).toHaveBeenCalledTimes(1)
    expect(onCancel).not.toHaveBeenCalled()
  })

  it.each(LOWER)('the file-drop overlay drops first, then the $name below hears Escape', async ({ priority }) => {
    const log: string[] = []
    render(<><Below log={log} priority={priority} /><DropHarness /></>)
    fireEvent.dragEnter(screen.getByTestId('drop-target'), { dataTransfer: fileTransfer() })
    expect(screen.getByTestId('chat-drop-overlay')).toBeInTheDocument()

    await press(document.body)
    // The overlay fades out, so it leaves the DOM after its exit animation.
    await waitFor(() => expect(screen.queryByTestId('chat-drop-overlay')).not.toBeInTheDocument())
    expect(log).toEqual([])

    await press(document.body)
    expect(log).toEqual(['below'])
  })
})
