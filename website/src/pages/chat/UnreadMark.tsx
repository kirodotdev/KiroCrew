import { memo } from 'react'
import { Circle } from 'lucide-react'
import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import HoverTip from '../../components/HoverTip'
import { MARK_CLS } from './PinnedMark'

/**
 * The mark a reply keeps on screen after Mark unread from here in its More
 * menu, so the reader can see which reply the chat's unread dot stands for. A
 * plain label: Mark as read sits in the same menu. Its hover tip says the mark
 * is kept for this browser tab only.
 */
const UnreadMark = memo(function UnreadMark() {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  return (
    <HoverTip label={i18nT('pages.chat.unreadMark.only_in_this_tab')}>
      <span className={MARK_CLS} data-testid="unread-mark">
        <Circle size={9} fill="currentColor" className="shrink-0" aria-hidden="true" />
        <span>{i18nT('pages.chat.unreadMark.unread')}</span>
      </span>
    </HoverTip>
  )
})

export default UnreadMark
