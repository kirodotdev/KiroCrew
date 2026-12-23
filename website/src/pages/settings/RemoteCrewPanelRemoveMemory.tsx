/**
 * Remove's choice about a crew's memory in the Kiro account.
 *
 * Keeping is the default and is what Remove always did. Deleting asks the crew,
 * through this gateway, to delete its own memory from the account one bounded
 * step at a time (`eraseCrewMemory`), before the row is removed. A step that
 * stops leaves the row where it is: the failure is shown here, the choice goes
 * back to keeping, and Remove waits for another click.
 */
import { useState } from 'react'

import { api } from '../../api/client'
import type { InstanceMemoryErase } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import { i18nT } from '../../i18n/t'

export type RemoveMemoryChoice = 'keep' | 'delete'

/** Why an erase stopped, and how many deletions the replies acknowledged. */
export interface EraseFailure {
  reason: string
  deleted: number
}

/** An erase that did not finish. The crew is not removed. */
export class EraseStopped extends Error {
  failure: EraseFailure
  constructor(failure: EraseFailure) {
    super(`memory erase stopped: ${failure.reason}`)
    this.failure = failure
  }
}

/** Steps one erase asks for at most. A crew's account memory is far smaller. */
export const MAX_ERASE_STEPS = 4000

/**
 * Ask the crew to delete its memory from the account until none is left.
 * Throws `EraseStopped` when a step stops, when a step leaves no fewer
 * memories than the one before it, or when the step limit is reached.
 */
export async function eraseCrewMemory(id: string): Promise<void> {
  let deleted = 0
  let left = Infinity
  for (let step = 0; step < MAX_ERASE_STEPS; step += 1) {
    let answer: InstanceMemoryErase
    try {
      answer = await api.eraseInstanceMemory(id)
    } catch {
      throw new EraseStopped({ reason: 'unreachable', deleted })
    }
    deleted += answer.deleted
    if (answer.state === 'done') return
    if (answer.state !== 'more') throw new EraseStopped({ reason: answer.reason, deleted })
    // Each step must leave fewer than the last, so the loop ends.
    if (answer.remaining >= left) break
    left = answer.remaining
  }
  throw new EraseStopped({ reason: 'unavailable', deleted })
}

/** Why it stopped, as the notice's title. */
export function eraseReasonText(reason: string): string {
  if (reason === 'unreachable') return i18nT('pages.settings.remoteCrewPanel.remove_memory_reason_unreachable')
  if (reason === 'sign_in') return i18nT('pages.settings.remoteCrewPanel.remove_memory_reason_sign_in')
  if (reason === 'sync_forbidden') return i18nT('pages.settings.remoteCrewPanel.remove_memory_reason_policy')
  return i18nT('pages.settings.remoteCrewPanel.remove_memory_reason_other')
}

/** A lost reply can follow a successful delete. Report acknowledgments, never infer what remains. */
export function eraseFailureText(failure: EraseFailure): string {
  return failure.deleted > 0
    ? i18nT('pages.settings.remoteCrewPanel.remove_memory_failed_partial')
    : i18nT('pages.settings.remoteCrewPanel.remove_memory_failed_none')
}

/**
 * The choice's state for the panel's Remove. `run` does what the choice says
 * before the crew is removed; `stopped` takes the error of a Remove that failed
 * and says whether it was the erase, which it then shows in the field.
 */
export function useRemoveMemory() {
  const [choice, setChoice] = useState<RemoveMemoryChoice>('keep')
  const [erasing, setErasing] = useState(false)
  const [failure, setFailure] = useState<EraseFailure | null>(null)
  return {
    field: { choice, onChoice: setChoice, erasing, failure },
    /** Keeping is the default each time the confirm step opens. */
    reset: () => { setChoice('keep'); setFailure(null) },
    run: async (id: string) => {
      setFailure(null)
      if (choice !== 'delete') return
      setErasing(true)
      try { await eraseCrewMemory(id) } finally { setErasing(false) }
    },
    stopped: (error: unknown): boolean => {
      if (!(error instanceof EraseStopped)) return false
      // Back to keeping: the next Remove click takes the crew off the list and
      // sends no further erase request.
      setFailure(error.failure)
      setChoice('keep')
      return true
    },
  }
}

const RADIO =
  'appearance-none w-4 h-4 shrink-0 rounded-full border-[1.5px] border-border-strong checked:border-accent checked:bg-accent cursor-pointer focus-ring-accent disabled:cursor-not-allowed disabled:opacity-60'

export function RemoveMemoryChoiceField({
  crewId,
  choice,
  onChoice,
  erasing,
  failure,
}: {
  crewId: string
  choice: RemoveMemoryChoice
  onChoice: (choice: RemoveMemoryChoice) => void
  /** The erase is running: the choice is locked and a status line shows. */
  erasing: boolean
  failure: EraseFailure | null
}) {
  const option = (value: RemoveMemoryChoice, label: string) => (
    <label className="flex items-center gap-2 text-[13px] text-text cursor-pointer">
      <input
        type="radio"
        aria-label={label}
        className={RADIO}
        name={`remove-memory-${crewId}`}
        checked={choice === value}
        disabled={erasing}
        onChange={() => onChoice(value)}
      />
      {label}
    </label>
  )
  return (
    <div className="mt-2 ml-[4.25rem]" data-testid="remove-memory-choice">
      <div
        role="radiogroup"
        aria-label={i18nT('pages.settings.remoteCrewPanel.remove_memory_legend')}
        className="flex flex-col gap-1.5"
      >
        {option('keep', i18nT('pages.settings.remoteCrewPanel.remove_memory_keep'))}
        {option('delete', i18nT('pages.settings.remoteCrewPanel.remove_memory_delete'))}
      </div>
      {choice === 'delete' && !erasing && (
        <p className="mt-1.5 text-[12px] text-warn">{i18nT('pages.settings.remoteCrewPanel.remove_memory_delete_note')}</p>
      )}
      {erasing && (
        <p className="mt-1.5 text-[12px] text-muted" role="status">{i18nT('pages.settings.remoteCrewPanel.remove_memory_deleting')}</p>
      )}
      {/* askAgent ON: nothing typed is at stake here, and an agent can look into why
          the crew could not be reached or is not signed in. */}
      {failure && !erasing && (
        <ErrorNotice
          askAgent
          className="mt-1.5"
          title={eraseReasonText(failure.reason)}
          message={eraseFailureText(failure)}
        />
      )}
    </div>
  )
}
