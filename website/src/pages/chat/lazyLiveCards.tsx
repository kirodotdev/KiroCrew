import { lazyRetry } from '../../components/lazyRetry'
import { loadBrowserLiveCard, loadComputerUseLiveCard } from '../../components/unpromptedChunkLoads'
import { i18nT } from '../../i18n/t'
import type { DrivingRun } from '../../types/drivingRun'
import { LiveCardRow, liveCardClass } from './liveCardShell'
import { runAnchor, type TurnLive } from './turnLiveCards'

/**
 * The chat's live cards, the agent's browser (`BrowserLiveCard`) and the window
 * Computer Use drives (`ComputerUseLiveCard`), loaded with the first turn that
 * draws one instead of with the dashboard: most chats never draw either. Which
 * rows anchor them is read without the cards (`browserLiveRow`, `computerUseRow`).
 *
 * While a running turn's card loads, its row shows an empty card frame; a past
 * turn's row shows nothing, as a past card often draws nothing. A failed load
 * shows its notice in the card's row, with Try Again.
 * No hand-off: the chat's composer below the card can hold an unsent draft.
 */
export const BrowserLiveCard = lazyRetry(loadBrowserLiveCard, {
  layout: 'block',
  title: () => i18nT('pages.chat.turnBlock.browser_card_load_failed'),
  scope: 'browser-live-card',
  read: true,
  askAgent: false,
})

export const ComputerUseLiveCard = lazyRetry(loadComputerUseLiveCard, {
  layout: 'block',
  title: () => i18nT('pages.chat.turnBlock.desktop_card_load_failed'),
  scope: 'computer-use-live-card',
  read: true,
  askAgent: false,
})

/** What a live card's row holds while its chunk loads. */
export const liveCardLoading = (
  <LiveCardRow>
    <div className={liveCardClass()} aria-busy="true" data-testid="live-card-loading">
      <div className="h-11" />
    </div>
  </LiveCardRow>
)

/** The card of a window a sub-agent drives. */
export const SubagentLiveCard = ({ sessionKey, run }: { sessionKey: string; run: DrivingRun }) => (
  <ComputerUseLiveCard sessionKey={sessionKey} run={run} anchorKey={runAnchor(run)} anchorTs={run.since} running={run.running} loading={run.running ? liveCardLoading : null} />
)

/** The same below a row that is no turn of its own: a prompt, or a lone reply, that a
 *  person retried from. The cards show while the row is hidden for the pinned prompt
 *  that stands in for its bubble (`data-pinned-standin`), as its actions do. */
export const RowLiveCards = ({ sessionKey, live }: { sessionKey: string | null | undefined; live: TurnLive | undefined }) => (
  sessionKey && live?.runs.length ? <div style={{ visibility: 'visible' }}>{live.runs.map(run => <SubagentLiveCard key={run.id} sessionKey={sessionKey} run={run} />)}</div> : null
)
