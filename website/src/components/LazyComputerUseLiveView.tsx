/**
 * The computer-use live view, loaded on the first frame or toggle that needs
 * it instead of with the dashboard: most dashboards never see a computer-use
 * session. The event that loads it is handed to the view as its seed, so that
 * first frame shows instead of waiting for the next one.
 */
import { useEffect, useState } from 'react'
import { COMPUTER_USE_FRAME_EVENT, type ComputerUseFrameDetail } from '../hooks/useComputerUseFrame'
import { i18nT } from '../i18n/t'
import { lazyRetry } from './lazyRetry'
import { loadComputerUseLiveView } from './unpromptedChunkLoads'

// An agent's frame mounts it, not a click, so its load never reloads the page
// (unpromptedChunkLoads.ts): a chunk that fails to load shows its notice here,
// with Try Again, and the rest of the dashboard stays up.
const ComputerUseLiveView = lazyRetry<{ seed?: ComputerUseFrameDetail | null }>(loadComputerUseLiveView, {
  layout: 'block',
  title: () => i18nT('components.linkPreview.load_failed'),
  scope: 'computer-use-live-view',
})

/** The view's own toggle event (`ComputerUseLiveView`). */
const TOGGLE_EVENT = 'kirocrew-toggle-computer-use-live'

export default function LazyComputerUseLiveView() {
  // undefined: nothing has asked for the view yet. null: the toggle did.
  const [seed, setSeed] = useState<ComputerUseFrameDetail | null | undefined>(undefined)
  const needed = seed !== undefined
  useEffect(() => {
    if (needed) return
    const onFrame = (event: Event) => {
      const detail = (event as CustomEvent<ComputerUseFrameDetail>).detail
      if (detail?.data) setSeed(detail)
    }
    const onToggle = () => setSeed(null)
    window.addEventListener(COMPUTER_USE_FRAME_EVENT, onFrame)
    window.addEventListener(TOGGLE_EVENT, onToggle)
    return () => {
      window.removeEventListener(COMPUTER_USE_FRAME_EVENT, onFrame)
      window.removeEventListener(TOGGLE_EVENT, onToggle)
    }
  }, [needed])
  if (!needed) return null
  return <ComputerUseLiveView seed={seed} />
}
