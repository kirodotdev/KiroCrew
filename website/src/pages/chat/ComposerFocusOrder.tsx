import { Fragment, type ReactNode } from 'react'
import { KeptHostMovesProvider, useKeptHostMoves } from '../../components/AdoptPaneHost'

interface ComposerFocusOrderProps {
  topDown: boolean
  transcript: ReactNode
  dock: ReactNode
}

/**
 * Puts the composer dock first for top-down keyboard navigation (WCAG 2.4.3).
 * The swap of the two keyed slots moves the transcript's DOM subtree when the
 * layout setting changes, and the browser reloads every iframe in a moved node
 * in place while its React owner stays mounted. So a flip counts as a kept-host
 * move: every `RemountOnHostMove` owner in the transcript (McpAppFrame,
 * WidgetFrame, ArtifactBody, HtmlDocumentFrame, CrewDynamicDashboard) remounts
 * with a new document, as on a side-panel move. The count is odd in top-down
 * and doubles an outer count, so an outer move still remounts them and the
 * bottom layout with no outer provider keeps 0. The dock slot does not remount.
 * A flip back to the bottom layout moves the dock instead, and the browser
 * drops the focus from a moved field. React's commit gives the focus and the
 * selection back to the field that held them before the commit.
 * The top-down dock slot is a zero-height flex item because its child is
 * absolute. `order-last` gives that child the old post-transcript paint order
 * without creating a stacking context.
 */
export default function ComposerFocusOrder({ topDown, transcript, dock }: ComposerFocusOrderProps) {
  const outerMoves = useKeptHostMoves()
  const transcriptSlot = (
    <Fragment key="transcript">
      <KeptHostMovesProvider value={outerMoves * 2 + (topDown ? 1 : 0)}>{transcript}</KeptHostMovesProvider>
    </Fragment>
  )
  const dockSlot = (
    <div key="dock" className={topDown ? 'order-last' : 'contents'} data-composer-focus-order-slot="">
      {dock}
    </div>
  )
  return <>{topDown ? [dockSlot, transcriptSlot] : [transcriptSlot, dockSlot]}</>
}
