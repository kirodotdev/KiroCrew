import { useEffect, useState } from 'react'
import { i18nT } from '../i18n/t'
import type { PromptStashState } from '../hooks/usePromptStash'
import ErrorNotice from './ErrorNotice'
import PromptStashPicker from './PromptStashPicker'

/** A short status line directly under the draft it describes. */
export default function PromptStashStatusLine({
  error = '',
  notice = '',
  noticeTone = 'warn',
  count,
  full,
  chordLabel,
  touch = false,
  reclaimCount = 0,
  onClearOtherSessions,
  onUndoDiscard,
  menuGlyph = '⋯',
  onRestoreOrList,
  canRestoreOrList = true,
}: Pick<PromptStashState, 'error' | 'notice' | 'noticeTone' | 'count' | 'full'> & {
  /** Makes the count a button that restores the draft or opens the list. */
  onRestoreOrList?: () => void
  /** False while the composer is read-only or busy: the count button ignores a press. */
  canRestoreOrList?: boolean
  /** Set while the last discard can be taken back; renders an Undo button. */
  onUndoDiscard?: () => void
  /** The glyph of the menu holding the stash rows (`+` or `⋯`). */
  menuGlyph?: string
  /** Entries other sessions hold, offered after a refusal at the byte budget. */
  reclaimCount?: number
  /** Deletes those entries. Called only from the confirm step. */
  onClearOtherSessions?: () => void
  chordLabel: string
  /** The host's touch signal (the one the hook and menu already take): the
   *  count's hint then points at the ⋯ menu, not at a chord a touch keyboard
   *  cannot press. */
  touch?: boolean
}) {
  // Two steps: the first press names the count and asks again, so a stray
  // click cannot delete drafts the user kept in other sessions.
  const [confirming, setConfirming] = useState(false)
  useEffect(() => { if (reclaimCount === 0) setConfirming(false) }, [reclaimCount])
  const reclaim = Boolean(notice) && reclaimCount > 0 && onClearOtherSessions !== undefined
  const hint = full
    ? (touch
      ? i18nT('components.promptStash.badge_full_hint_touch', { menu: menuGlyph })
      : i18nT('components.promptStash.badge_full_hint', { chord: chordLabel }))
    : (touch
      ? i18nT('components.promptStash.badge_hint_touch', { menu: menuGlyph })
      : i18nT('components.promptStash.badge_hint', { chord: chordLabel }))
  return (
    <>
      {(error || notice || count > 0) && (
        // With the clear offer showing, the row wraps: the notice takes a full line and the offer and count sit under it, so a
        // 320px composer never has to fit three intrinsic widths on one line (ChatInput's wrapper clips overflow).
        <div data-testid="prompt-stash-status-line" className={`flex min-w-0 max-w-full items-start justify-between gap-2 px-2.5 pt-1 text-left ${reclaim ? 'flex-wrap gap-y-0.5' : ''}`}>
          {error ? (
            <>
              {/* No hand-off: the unsent composer draft this stash failed to save is still only in the composer, and the hand-off would unmount it.
                  Wraps rather than truncates: this is the one message whose second half ("Your draft is still in the composer") is the recovery, and a
                  one-line clamp cuts exactly that half first at phone widths. The status line sits on its own row above the buttons, so wrapping
                  grows the row instead of pushing the action row off-screen; the short notices beside it keep their one-line bound. */}
              <ErrorNotice
                variant="inline"
                message={error}
                testId="prompt-stash-error"
                className="w-full min-w-0 max-w-full"
              />
            </>
          ) : notice ? (
            <span
              aria-hidden="true"
              data-testid="prompt-stash-notice"
              className={`block min-w-0 max-w-full flex-1 break-words text-[12px] ${reclaim ? 'basis-full' : ''} ${noticeTone === 'ok' ? 'text-text' : 'text-warn'}`}
            >
              {notice}
            </span>
          ) : <span aria-hidden="true" />}
          {/* Beside the error too: a refused Undo keeps the discarded draft, so
              the user can free a slot and try again. */}
          {(notice || error) && onUndoDiscard && (
            <button
              type="button"
              data-testid="prompt-stash-undo-discard"
              onClick={onUndoDiscard}
              className="shrink-0 rounded px-1.5 text-[12px] text-text underline underline-offset-2 focus-visible:outline focus-visible:outline-2"
            >
              {i18nT('components.promptStash.undo_discard')}
            </button>
          )}
          {reclaim && (
            <button
              type="button"
              data-testid={confirming ? 'prompt-stash-clear-others-confirm' : 'prompt-stash-clear-others'}
              onClick={() => {
                if (!confirming) { setConfirming(true); return }
                setConfirming(false)
                onClearOtherSessions()
              }}
              className={`min-w-0 max-w-full flex-1 break-words rounded px-1.5 text-left text-[12px] underline underline-offset-2 focus-visible:outline focus-visible:outline-2 ${confirming ? 'text-danger' : 'text-text'}`}
            >
              {confirming
                ? i18nT('components.promptStash.clear_others_confirm', { count: reclaimCount })
                : i18nT('components.promptStash.clear_others', { count: reclaimCount })}
            </button>
          )}
          {/* The count is the way back to the drafts it counts: pressing it does what the chord does in an empty input. Underlined
              at rest, like Undo beside it: a phone has no hover to show that it can be pressed. Plain text
              beside the clear offer: that state always has a draft in the input (only a stash is refused at the budget), so the
              count could not restore there, and the row would hold a third button (max-two-buttons-per-row). */}
          {count > 0 && (onRestoreOrList && !reclaim ? (
            <button
              type="button"
              data-testid="prompt-stash-count"
              title={hint}
              // aria-disabled, not disabled: the composer goes busy while the count may hold focus (voice, optimize), and a
              // disabled button would drop that focus and its tooltip. The hook ignores the press while busy.
              aria-disabled={!canRestoreOrList}
              onClick={() => { if (canRestoreOrList) onRestoreOrList() }}
              className={`shrink-0 select-none rounded px-1 -mx-1 text-[12px] tabular-nums underline underline-offset-2 focus-visible:outline focus-visible:outline-2 aria-disabled:cursor-default aria-disabled:no-underline ${full ? 'text-warn' : 'text-muted'}`}
            >
              {i18nT('components.promptStash.badge', { count })}
              <span className="sr-only">. {i18nT('components.promptStash.menu_restore')}</span>
            </button>
          ) : (
            <span
              data-testid="prompt-stash-count"
              title={hint}
              className={`shrink-0 select-none text-[12px] tabular-nums ${full ? 'text-warn' : 'text-muted'}`}
            >
              {i18nT('components.promptStash.badge', { count })}
              <span className="sr-only">. {hint}</span>
            </span>
          ))}
        </div>
      )}
    </>
  )
}

/** The composer's stash status: a polite live region, always mounted before
 *  the first action so loading the visible stash UI never delays or loses its
 *  screen-reader announcement, and the visible line while there is something
 *  to say. The inner span is keyed by the announcement sequence so a refusal
 *  repeated word for word (a second chord press at the cap) still replaces the
 *  text node, which is what makes the region speak it again. */
export function PromptStashStatusRegion({ stash, chordLabel, touch, menuGlyph, onFocusInput }: {
  stash: PromptStashState
  chordLabel: string
  touch: boolean
  menuGlyph: string
  /** Puts focus back in the message input after the list restores or closes on Escape. */
  onFocusInput: () => void
}) {
  const { pickerEntries } = stash
  return (
    <>
      <span className="sr-only" aria-live="polite" aria-atomic="true" data-testid="prompt-stash-status">
        <span key={stash.announcementKey} data-testid="prompt-stash-status-text">{stash.announcement}</span>
      </span>
      {pickerEntries && <PromptStashPicker stash={{ ...stash, pickerEntries }} touch={touch} onFocusInput={onFocusInput} />}
      {(stash.error || stash.notice || stash.count > 0) && (
        <PromptStashStatusLine
          error={stash.error}
          notice={stash.notice}
          noticeTone={stash.noticeTone}
          count={stash.count}
          full={stash.full}
          chordLabel={chordLabel}
          touch={touch}
          reclaimCount={stash.reclaimCount}
          menuGlyph={menuGlyph}
          onClearOtherSessions={stash.clearOtherSessions}
          onUndoDiscard={stash.canUndoDiscard ? stash.undoDiscard : undefined}
          canRestoreOrList={stash.canRestoreOrList}
          onRestoreOrList={() => {
            stash.restoreOrList()
            // A restore removes the line the focus was on: hand it to the input, as the list does after a restore.
            // A list that opens takes focus itself when it mounts; on touch the keyboard stays down.
            if (!touch) onFocusInput()
          }}
        />
      )}
    </>
  )
}
