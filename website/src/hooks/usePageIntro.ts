import { useRef, useState } from 'react'
import { i18nT } from '../i18n/t'
import { isEmbeddedPane } from '../lib/embedded'
import { savePrefExplicitly } from '../lib/uiPrefs'
import { useAppDispatch } from '../store'
import { setAgentSwitchNotice } from '../store/chatSlice'
import { PREVIEW_FIRST_RUN_CARDS } from '../utils/previewFlags'
import { safeGetItem } from '../utils/safeStorage'
import { useViewerIsNotOwner } from './sharedCrew/useSharedCrew'
import { usePreviewFlag } from './usePreviewFlag'

/** One key a page, and `all` for every page. Listed in `DURABLE_PREF_KEYS`, so the host backs them up. */
const answerKey = (which: 'schedule' | 'all') => `kirocrew:page-intro-dismissed:${which}`
const closed = (which: 'schedule' | 'all') => safeGetItem(answerKey(which)) === '1'

/**
 * One visit of a page that has a page guide (`components/PageIntro.tsx`), part of
 * the `first_run_cards` preview. A visit is one mount of the page.
 *
 * Whether the guide shows is decided once, as the page opens, so it never appears
 * later and pushes the page down. After that it can only go, for the whole visit: the
 * user answers, the preview is switched off, or the gateway says the viewer is not the
 * owner. Until it has said so the viewer counts as the owner, whose answer is stored:
 * an owner whose check fails can still close the guide.
 */
export function usePageIntro(page: 'schedule') {
  const dispatch = useAppDispatch()
  const previewOn = usePreviewFlag(PREVIEW_FIRST_RUN_CARDS)
  const contentRef = useRef<HTMLDivElement>(null)
  const [offered] = useState(() => previewOn && !isEmbeddedPane() && !closed(page) && !closed('all'))
  const [gone, setGone] = useState(false)
  const { notOwner } = useViewerIsNotOwner(undefined, offered)
  if (offered && !gone && (!previewOn || notOwner)) setGone(true)

  const answer = (which: 'schedule' | 'all') => {
    // Before the guide goes, or the focus would fall back to the document.
    contentRef.current?.focus({ preventScroll: true })
    setGone(true)
    if (!savePrefExplicitly(answerKey(which), '1')) {
      dispatch(setAgentSwitchNotice({ message: i18nT('components.pageIntro.save_failed'), error: true }))
    }
  }

  return {
    shown: offered && !gone,
    /** The page's content: where the focus goes once the guide is closed. */
    contentRef,
    /** Still true once the guide is closed: a browser takes the focus off an element that stops being focusable. */
    focusable: offered,
    close: () => answer(page),
    turnOff: () => answer('all'),
  }
}
