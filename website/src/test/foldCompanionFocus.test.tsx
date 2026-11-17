/**
 * Keyboard focus across a book-pose pane allocation change (lib/foldCompanion.ts):
 * the side panel opening hides the sessions list, and closing it brings the list
 * back. Focus inside the pane that leaves moves to the pane that arrives, never to
 * the document body; focus anywhere else stays where it is. Each case runs with
 * the View Transitions API (stubbed to run its update at once) and without it.
 */
import { afterEach, describe, expect, it } from 'vitest'
import { act, cleanup, render, screen } from '@testing-library/react'
import { useFoldCompanionLayout } from '../lib/foldCompanion'
import type { ViewportSegment } from '../hooks/useViewportSegments'

const TAB: ViewportSegment[] = [{ x: 0, width: 475.5 }, { x: 475.5, width: 475.5 }]

/** The chat page's panes as the companion layout draws them. */
/** `keepList` models the drawer's exit animation: the list stays mounted (and
 *  can keep focus) through the commit that settles focus. `keepPanel` is a side
 *  panel that stays open through an unfold; `panelExiting` one that is leaving
 *  but still mounted through that commit (its own exit). */
function Page({ wanted, segments = TAB, keepPanel = false, keepList = false, panelExiting = false }: { wanted: boolean; segments?: ViewportSegment[] | null; keepPanel?: boolean; keepList?: boolean; panelExiting?: boolean }) {
  const shown = useFoldCompanionLayout({ wanted, segments, isMobile: false, publish: false, panelStays: keepPanel })
  return (
    <div>
      {(!shown || keepList) && (
        <div data-ui-location="sessions.list" data-testid="sessions">
          <div role="button" tabIndex={0} data-testid="row-other">Other</div>
          <div role="button" tabIndex={0} aria-current="true" data-testid="row-active">Active</div>
        </div>
      )}
      <div className="chat-container"><button type="button" data-testid="transcript-control">Copy</button></div>
      <textarea aria-label="Message" data-composer-input="" data-testid="composer" />
      {(shown || keepPanel || panelExiting) && (
        <div data-vt-panel="" data-testid="panel">
          <button type="button" data-testid="panel-control">Close</button>
        </div>
      )}
    </div>
  )
}

type Doc = Document & { startViewTransition?: (cb: () => void) => { finished: Promise<unknown> } }

describe.each([
  ['with the View Transitions API', true],
  ['without the View Transitions API', false],
] as const)('focus across a pane allocation change, %s', (_name, withApi) => {
  const doc = document as Doc
  const before = doc.startViewTransition
  const install = () => {
    if (withApi) doc.startViewTransition = cb => { cb(); return { finished: Promise.resolve() } }
    else delete doc.startViewTransition
  }
  afterEach(() => {
    cleanup()
    if (before) doc.startViewTransition = before
    else delete doc.startViewTransition
  })

  it('a focused sessions row, then the panel takes the segment: focus moves into the side panel', async () => {
    install()
    const { rerender } = render(<Page wanted={false} />)
    act(() => { screen.getByTestId('row-other').focus() })
    rerender(<Page wanted />)
    await act(async () => {})
    expect(screen.queryByTestId('sessions')).toBeNull()
    expect(document.activeElement).not.toBe(document.body)
    expect(screen.getByTestId('panel').contains(document.activeElement)).toBe(true)
  })

  it('a focused side-panel control, then the panel closes: focus moves to the selected sessions row', async () => {
    install()
    const { rerender } = render(<Page wanted />)
    act(() => { screen.getByTestId('panel-control').focus() })
    rerender(<Page wanted={false} />)
    await act(async () => {})
    expect(screen.queryByTestId('panel')).toBeNull()
    expect(document.activeElement).toBe(screen.getByTestId('row-active'))
  })

  it('a focused transcript control that stays: focus is unchanged either way', async () => {
    install()
    const { rerender } = render(<Page wanted={false} />)
    act(() => { screen.getByTestId('transcript-control').focus() })
    rerender(<Page wanted />)
    await act(async () => {})
    expect(document.activeElement).toBe(screen.getByTestId('transcript-control'))
    rerender(<Page wanted={false} />)
    await act(async () => {})
    expect(document.activeElement).toBe(screen.getByTestId('transcript-control'))
  })
})

describe('focus across a fold that brings the companion layout up at once', () => {
  afterEach(cleanup)
  it('regression pin for GPT block on dd9446856e (foldCompanion.ts:268): a focused sessions control, then the window folds with the panel open: focus moves into the side panel', async () => {
    const { rerender } = render(<Page wanted={false} segments={null} />)
    act(() => { screen.getByTestId('row-other').focus() })
    rerender(<Page wanted segments={TAB} />)
    await act(async () => {})
    expect(screen.queryByTestId('sessions')).toBeNull()
    expect(screen.getByTestId('panel').contains(document.activeElement)).toBe(true)
  })
  it('regression pin for Opus block r40 (e0cb65fc20): a focused side-panel control, then the window unfolds and the panel stays on screen: focus stays on it', async () => {
    const { rerender } = render(<Page wanted segments={TAB} keepPanel />)
    act(() => { screen.getByTestId('panel-control').focus() })
    rerender(<Page wanted={false} segments={null} keepPanel />)
    await act(async () => {})
    expect(screen.getByTestId('sessions')).toBeInTheDocument()
    expect(document.activeElement).toBe(screen.getByTestId('panel-control'))
  })
  it('regression pin for GPT block r41 (681c1ca693): a focused side-panel control, then the window unfolds and the panel leaves: focus moves to the selected sessions row', async () => {
    const { rerender } = render(<Page wanted segments={TAB} />)
    act(() => { screen.getByTestId('panel-control').focus() })
    rerender(<Page wanted={false} segments={null} />)
    await act(async () => {})
    expect(screen.queryByTestId('panel')).toBeNull()
    expect(document.activeElement).toBe(screen.getByTestId('row-active'))
  })
  it('regression pin for Opus block r42 (e6cab739a0): a focused sessions row, then the window folds while the exiting list is still mounted: focus moves into the side panel', async () => {
    const { rerender } = render(<Page wanted={false} segments={null} keepList />)
    act(() => { screen.getByTestId('row-other').focus() })
    rerender(<Page wanted segments={TAB} keepList />)
    await act(async () => {})
    expect(screen.getByTestId('panel').contains(document.activeElement)).toBe(true)
  })
  it('regression pin for Opus block r42 (e6cab739a0): a focused side-panel control, then the window unfolds and the panel leaves but is still mounted: focus moves to the selected sessions row', async () => {
    const { rerender } = render(<Page wanted segments={TAB} panelExiting />)
    act(() => { screen.getByTestId('panel-control').focus() })
    rerender(<Page wanted={false} segments={null} panelExiting />)
    await act(async () => {})
    expect(document.activeElement).toBe(screen.getByTestId('row-active'))
  })
  it('a focused side-panel control, then the panel closes beside a fold through the morph: focus moves to the selected sessions row once the list is back', async () => {
    const Closing = ({ open }: { open: boolean }) => {
      const shown = useFoldCompanionLayout({ wanted: open, segments: TAB, isMobile: false, publish: false, panelStays: open })
      return (
        <div>
          {!shown && (
            <div data-ui-location="sessions.list">
              <div role="button" tabIndex={0} aria-current="true" data-testid="row-active">Active</div>
            </div>
          )}
          <textarea aria-label="Message" data-composer-input="" />
          {shown && <div data-vt-panel=""><button type="button" data-testid="panel-control">Close</button></div>}
        </div>
      )
    }
    const { rerender } = render(<Closing open />)
    act(() => { screen.getByTestId('panel-control').focus() })
    rerender(<Closing open={false} />)
    await act(async () => {})
    expect(document.activeElement).toBe(screen.getByTestId('row-active'))
  })
})
