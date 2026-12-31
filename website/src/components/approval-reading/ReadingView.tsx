import type { ReactNode } from 'react'
import { i18nT } from '../../i18n/t'
import { lazyRetry } from '../lazyRetry'

export interface ReadingViewProps {
  /** The reading's id, or none when this card has none. */
  id?: string
  /** The call's other arguments, as JSON or as the text that came. */
  args?: string
  /** The card's heading: a `description` that only repeats it gets no row. */
  title?: string
  /** Start with the steps closed (the compact request cards). */
  foldSteps?: boolean
  /** The command as sent: shown while there is no reading to draw. */
  fallback: ReactNode
  /** Kind, time and reason: shares the switch's row. */
  meta?: string
  /** The host already says when there is more below. */
  hostCues?: boolean
  /** *meta* is a sentence: it takes its own row, the hint and switch the next. */
  metaRow?: boolean
  /** A narrow list row: no "hover or tap" hint beside the switch. */
  noHint?: boolean
  /** A compact card: the steps scroll in a box of their own, below the switch. */
  capSteps?: boolean
}

// The view and its sentences are large and only a card with a reading needs them.
// No hand-off: the composer beside the card holds a draft.
const Loaded = lazyRetry(() => import('./ReadingBody'), {
  layout: 'inline',
  title: () => i18nT('components.approvalReading.raw_only'),
  scope: 'approval-reading',
  askAgent: false,
  read: true,
})

/** The command as sent stands in while the view loads, and stays if it cannot. */
export function ReadingView(props: ReadingViewProps) {
  return props.id ? <Loaded {...props} id={props.id} loading={props.fallback} keepOnFailure={props.fallback} /> : <>{props.fallback}</>
}
