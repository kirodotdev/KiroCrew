/* The composer chips that load in their own chunks. A chunk that fails to load
   shows its failure in the chip's own place in the composer, with Try Again and
   Reload page, so the throw never reaches the chat route's boundary and the
   chat page around the composer, sessions sidebar included, stays usable. */
import { createElement, type ComponentProps } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../../api/client'
import { isOwnerOnlyRefusal, SLOT_ENVIRONMENT_RETRY, slotEnvironmentQueryKey } from '../sessionEnvironmentHooks'
import { lazyRetry } from '../lazyRetry'
import { i18nT } from '../../i18n/t'

export const SessionAutomationPopover = lazyRetry(() => import('../SessionAutomationPopover'), {
  layout: 'inline',
  title: () => i18nT('components.chatInput.automation_load_failed'),
  scope: 'composer-automation',
})

const SessionEnvironmentChipLoader = lazyRetry(() => import('../SessionEnvironmentChip'), {
  layout: 'inline',
  title: () => i18nT('components.chatInput.environment_load_failed'),
  scope: 'composer-environment',
  read: true,
})

/** The environment chip, mounted only while it has something to draw: a
 *  profile to offer or bound, or a failed read to report. Otherwise it would
 *  draw nothing (no Session Environments profile, the usual case, or a
 *  teammate's `owner_only` refusal), so its chunk stays out of the chat open
 *  and its turn-end re-read is not sent. The check below mirrors the chip's own
 *  return-null rule in `SessionEnvironmentChip.tsx`: a change to one changes
 *  both. Reads the chat's shared environment query, which the composer already
 *  reads, so the check adds no request. */
export function SessionEnvironmentChip(props: ComponentProps<typeof SessionEnvironmentChipLoader>) {
  const { data, error, failureReason } = useQuery({
    queryKey: slotEnvironmentQueryKey(props.slot),
    queryFn: ({ signal }) => api.chatSlotEnvironment(props.slot, signal),
    staleTime: 30_000,
    ...SLOT_ENVIRONMENT_RETRY,
  })
  // A failed attempt still being retried counts: the chip mounted now joins the
  // retry, where one mounted after the last attempt would read again.
  const failure = error ?? failureReason
  const drawsNothing = failure
    ? isOwnerOnlyRefusal(failure)
    : !data || !Array.isArray(data.profiles) || (data.profiles.length === 0 && data.profile == null)
  return drawsNothing ? null : createElement(SessionEnvironmentChipLoader, props)
}
