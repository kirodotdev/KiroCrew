import { useAppSelector } from '../../../store'
import { historyWindowOf } from '../../../store/chatSlice'
import EarlierMessagesBar from '../EarlierMessagesBar'
import OlderMessagesSpinner from '../OlderMessagesSpinner'

/**
 * The line below a window of old rows: a spinner while the next page is on its way, and
 * the earlier-messages bar with its Retry once that page could not be read. The bar is in
 * the line as long as the window is drawn, unseen while nothing failed: the line has its
 * height in every language and at every width, so nothing it shows moves the rows. The
 * space below it keeps Retry clear of the round jump-to-latest button.
 */
export default function NewerMessagesBar(props: { onLoad: () => void; onFocusRelease: () => void }) {
  const loading = useAppSelector(s => !!historyWindowOf(s.chat)?.newerRead)
  const failed = useAppSelector(s => !!historyWindowOf(s.chat)?.newerError)
  return (
    <div className="relative pb-4" data-testid="below-old-rows">
      {/* The key ends the bar with its failure: as it unmounts, it hands its focus on. */}
      <div key={String(failed)} className={failed ? '' : 'invisible'} aria-hidden={!failed}>
        <EarlierMessagesBar newer failed loading={loading} {...props} />
      </div>
      {loading && !failed && <div className="absolute inset-0 flex items-center justify-center"><OlderMessagesSpinner newer /></div>}
    </div>
  )
}
