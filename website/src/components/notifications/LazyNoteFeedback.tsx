/**
 * The bell's note feedback parts, loaded with the first note that mounts one
 * instead of with the dashboard.
 *
 * Only a note the gateway stamped `learn_bot` or `learned_rule` mounts a part,
 * and only a note delivered while `dashboard.note_feedback` was on (it is off by
 * default) carries either, so in a Crew that never turns the switch on the bell
 * never loads them. Opening Settings loads `./NoteFeedback` too: its Learned
 * rules section imports `useNoteFeedbackGate` and `useUndoRule` from it. A
 * failed load shows its notice in the part's place, with Try Again.
 */
import type { ComponentProps } from 'react'
import type {
  NoteFeedbackReadError as ReadErrorPart,
  NoteFeedbackRow as RowPart,
  NoteRuleTag as TagPart,
} from './NoteFeedback'
import { lazyRetry } from '../lazyRetry'
import { i18nT } from '../../i18n/t'

const OPTIONS = {
  layout: 'inline',
  title: () => i18nT('components.appHost.failed_to_load'),
  scope: 'note-feedback',
} as const

export const NoteFeedbackRow = lazyRetry<ComponentProps<typeof RowPart>>(
  () => import('./NoteFeedback').then(m => ({ default: m.NoteFeedbackRow })),
  OPTIONS,
)

export const NoteRuleTag = lazyRetry<ComponentProps<typeof TagPart>>(
  () => import('./NoteFeedback').then(m => ({ default: m.NoteRuleTag })),
  OPTIONS,
)

export const NoteFeedbackReadError = lazyRetry<ComponentProps<typeof ReadErrorPart>>(
  () => import('./NoteFeedback').then(m => ({ default: m.NoteFeedbackReadError })),
  OPTIONS,
)
