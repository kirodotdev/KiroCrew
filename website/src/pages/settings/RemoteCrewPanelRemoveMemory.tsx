/**
 * Remove's choice about a crew's memory in the Kiro account.
 *
 * Keeping is the default and is what Remove always did. Deleting asks the crew,
 * through this gateway, to delete its own memory from the account one bounded
 * step at a time (`eraseCrewMemory`), before the row is removed. A step that
 * stops leaves the row where it is: the failure is shown here and the choice
 * stays on deleting, so another Remove click asks the crew again. While
 * deleting is chosen, the confirm button names both steps in order
 * (`erasesFirst`). Removing without deleting is the owner's own move to the
 * keep option.
 *
 * Delete on a crew Kiro Crew launched asks the same thing, and there the order
 * is the whole point: only the crew can delete its account memory, so the erase
 * finishes before the machine is destroyed, and an erase that stops destroys
 * nothing.
 *
 * Deleting is the Crew owner's (`account_memory.manage`). A Shared Crew
 * teammate sees the choice held at keeping with the reason, and no erase is
 * asked for: the gateway would refuse it.
 */
import { useState } from 'react'

import { api } from '../../api/client'
import type { InstanceMemoryErase } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'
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

/** Steps one erase asks for at most: 200,000 memories at a step's 50. */
export const MAX_ERASE_STEPS = 4000

/**
 * Ask the crew to delete its memory from the account until none is left.
 * Throws `EraseStopped` when a step stops, when a step that says more is left
 * deleted nothing, or when the step limit is reached.
 */
export async function eraseCrewMemory(id: string): Promise<void> {
  let deleted = 0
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
    // A step lists only as far as it deletes, so `remaining` is not the
    // account's total and need not fall. A step that deleted nothing made no
    // progress; with the step limit, that ends the loop.
    if (answer.deleted <= 0) break
  }
  throw new EraseStopped({ reason: 'unavailable', deleted })
}

/** Why it stopped, as the notice's title. */
export function eraseReasonText(reason: string): string {
  if (reason === 'unreachable') return i18nT('pages.settings.remoteCrewPanel.remove_memory_reason_unreachable')
  if (reason === 'sign_in') return i18nT('pages.settings.remoteCrewPanel.remove_memory_reason_sign_in')
  if (reason === 'sync_forbidden') return i18nT('pages.settings.remoteCrewPanel.remove_memory_reason_policy')
  if (reason === 'shared_crew') return i18nT('pages.settings.remoteCrewPanel.remove_memory_reason_shared_crew')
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
  const held = useOwnerOnlyAction('account_memory.manage')
  const [picked, setChoice] = useState<RemoveMemoryChoice>('keep')
  const [erasing, setErasing] = useState(false)
  const [failure, setFailure] = useState<EraseFailure | null>(null)
  // Held, the choice is keeping whatever was picked before the answer came.
  const choice: RemoveMemoryChoice = held ? 'keep' : picked
  return {
    field: { choice, onChoice: setChoice, erasing, failure, held },
    /** Deleting is chosen: the confirm click asks the crew to delete its account memory first. */
    erasesFirst: choice === 'delete',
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
      // The choice stays on deleting: the next click asks the crew again and
      // never does less than was chosen. Keeping is for the owner to pick.
      setFailure(error.failure)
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
  held = false,
  crewDeleted = false,
}: {
  crewId: string
  choice: RemoveMemoryChoice
  onChoice: (choice: RemoveMemoryChoice) => void
  /** The erase is running: the choice is locked and a status line shows. */
  erasing: boolean
  failure: EraseFailure | null
  /** Deleting is the Crew owner's and this viewer is not the owner. */
  held?: boolean
  /** The confirm step is Delete on a launched crew: its machine goes too. */
  crewDeleted?: boolean
}) {
  const option = (value: RemoveMemoryChoice, label: string) => (
    <label className="flex items-center gap-2 text-[13px] text-text cursor-pointer">
      <input
        type="radio"
        aria-label={label}
        className={RADIO}
        name={`remove-memory-${crewId}`}
        checked={choice === value}
        disabled={erasing || (held && value === 'delete')}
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
      {held && (
        <p className="mt-1.5 text-[12px] text-muted" data-testid="remove-memory-owner-only">{i18nT('sharedCrew.owner_only')}</p>
      )}
      {choice === 'delete' && !erasing && (
        <p className="mt-1.5 text-[12px] text-warn">
          {crewDeleted
            ? i18nT('pages.settings.remoteCrewPanel.delete_memory_delete_note')
            : i18nT('pages.settings.remoteCrewPanel.remove_memory_delete_note')}
        </p>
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
          // The crew's own state first: a reader must not wonder whether it is gone.
          message={`${crewDeleted
            ? i18nT('pages.settings.remoteCrewPanel.remove_memory_failed_not_deleted')
            : i18nT('pages.settings.remoteCrewPanel.remove_memory_failed_not_removed')} ${eraseFailureText(failure)}`}
        />
      )}
    </div>
  )
}
