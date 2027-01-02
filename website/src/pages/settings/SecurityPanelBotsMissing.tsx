/**
 * Settings -> Security: something outside the dashboard took Bots out of the
 * settings.
 *
 * The gateway keeps the settings that were in effect before. The owner puts them
 * back, or keeps the change. Putting back also brings back the keys and tokens
 * of that time, and undoes whatever changed since the loss, so the card says both
 * before the owner presses. The gateway refuses a press over settings the card
 * did not show (409 `settings_changed`), and the card is then read again. After a
 * put back, the same card says so, with an Undo that opens the question again, until
 * the owner dismisses it or leaves the page.
 *
 * Rendered in the Security sub-nav's `banner` slot, so the bell note's link
 * lands on it whichever section is open. Nothing renders while no Bots are
 * missing, nor for a viewer who is not the owner (the read is refused).
 */
import { useEffect } from 'react'
import { AnimatePresence, motion } from 'framer-motion'
import OwnerOnly from '../../components/OwnerOnly'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Check, X } from 'lucide-react'
import { api, type BotsMissingData, type BotsMissingLoss } from '../../api/client'
import { apiErrorCode } from '../../api/apiError'
import { Btn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { isOwnerOnlyRefusal } from '../../components/sessionEnvironmentHooks'
import { useMeasuredHeight } from '../../hooks/useMeasuredHeight'
import { fmtDateTime } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { reportForError } from '../../utils/errorReport'
import { BOTS_MISSING_QUERY_KEY, BOTS_MISSING_SETTING_ID, useBotsMissing } from './botsMissingQuery'

/** The settings that were put back: which loss they answered, how many Bots they
 *  hold, and whether the gateway can still undo it. */
export interface BotsRestored { at: string; count: number; undo: boolean }

function BotsMissingDetails({ loss, onRestored }: { loss: BotsMissingLoss; onRestored: (restored: BotsRestored | null) => void }) {
  const qc = useQueryClient()
  // The loss and the version travel with the call, read when the button was
  // pressed: the owner answered the card they saw.
  const run = useMutation({
    mutationFn: ({ putBack, at, over }: { putBack: boolean; at: string; over: string }) =>
      putBack ? api.putBackBots(at, over) : api.keepBotsMissing(at),
    onSuccess: (data: BotsMissingData, { putBack, at }) => {
      onRestored(putBack ? { at, count: loss.before, undo: data.undo === true } : null)
      qc.setQueryData(BOTS_MISSING_QUERY_KEY, data)
    },
    onSettled: () => void qc.invalidateQueries({ queryKey: BOTS_MISSING_QUERY_KEY }),
  })
  const answer = (putBack: boolean) => run.mutate({ putBack, at: loss.at, over: loss.over })
  // Still off after a success, while the card folds away.
  const answered = run.isPending || run.isSuccess
  const errorText = !run.isError
    ? ''
    : apiErrorCode(run.error) === 'settings_changed'
      ? i18nT('pages.settings.securityPanel.botsMissing.settings_changed')
      : run.error instanceof Error ? run.error.message : String(run.error)

  return (
    <>
      <div className="flex items-start gap-2 min-w-0">
        <AlertTriangle size={14} className="shrink-0 mt-0.5 text-warn-text" aria-hidden="true" />
        <div className="min-w-0">
          <h3 className="m-0 text-[13px] font-medium text-text break-words">
            {i18nT('components.notifications.systemNote.bots_missing_title')}
          </h3>
          <p className="m-0 mt-0.5 text-[12px] text-muted leading-relaxed">
            {loss.since
              ? i18nT('pages.settings.securityPanel.botsMissing.version', { count: loss.before, time: fmtDateTime(loss.since) })
              : i18nT('pages.settings.securityPanel.botsMissing.version_gone')}
          </p>
          {loss.since && loss.changed_since && (
            <p data-testid="bots-missing-changed-since" className="m-0 mt-0.5 text-[12px] text-warn-text leading-relaxed">
              {i18nT('pages.settings.securityPanel.botsMissing.changed_since')}
            </p>
          )}
          {loss.since && loss.can_undo && (
            <p data-testid="bots-missing-saved-first" className="m-0 mt-0.5 text-[12px] text-muted leading-relaxed">
              {i18nT('pages.settings.securityPanel.botsMissing.saved_first')}
            </p>
          )}
          {loss.since && (
            <p data-testid="bots-missing-kept-anyway" className="m-0 mt-0.5 text-[12px] text-muted leading-relaxed">
              {i18nT('pages.settings.securityPanel.botsMissing.kept_anyway')}
            </p>
          )}
        </div>
      </div>
      {run.isError && <ErrorNotice askAgent message={errorText} report={reportForError(run.error)} />}
      <div className="flex flex-wrap gap-2">
        {loss.since && (
          <Btn primary disabled={answered} onClick={() => answer(true)}>
            {i18nT('pages.settings.securityPanel.botsMissing.put_back')}
          </Btn>
        )}
        {/* Filled, with the strong edge: the plain edge vanishes on the tint. */}
        <Btn className="border-border-strong bg-bg-elevated" disabled={answered} onClick={() => answer(false)}>
          {loss.now > 0
            ? i18nT('pages.settings.securityPanel.botsMissing.keep', { count: loss.now })
            : i18nT('pages.settings.securityPanel.botsMissing.keep_none')}
        </Btn>
      </div>
    </>
  )
}

/** The answer after a put back: the sentence, Undo while it is possible, and a dismiss. */
function BotsRestoredLine({ restored, onRestored }: {
  restored: BotsRestored
  onRestored: (restored: BotsRestored | null) => void
}) {
  const qc = useQueryClient()
  const undo = useMutation({
    mutationFn: (at: string) => api.undoPutBackBots(at),
    onSuccess: (data: BotsMissingData) => {
      qc.setQueryData(BOTS_MISSING_QUERY_KEY, data)
      onRestored(null)
    },
  })
  const code = undo.isError ? apiErrorCode(undo.error) : undefined
  // The gateway forgets the last put back when it restarts (`not_open`).
  const tooLate = code === 'settings_changed' || code === 'not_open' || code === 'version_gone'
  const errorText = tooLate
    ? i18nT('pages.settings.securityPanel.botsMissing.undo_moved')
    : undo.error instanceof Error ? undo.error.message : String(undo.error)
  const dismiss = i18nT('components.errorNotice.dismiss')
  return (
    <>
      <div className="flex items-start gap-2 min-w-0">
        <Check size={14} className="shrink-0 mt-0.5 text-ok" aria-hidden="true" />
        <p role="status" data-testid="bots-missing-restored" className="m-0 min-w-0 flex-1 text-[13px] text-text break-words">
          {i18nT('pages.settings.securityPanel.botsMissing.restored', { count: restored.count })}
        </p>
        <Btn
          type="button"
          className="shrink-0 mt-0.5 border-0 p-0 text-muted hover:text-text hover:bg-transparent"
          aria-label={dismiss}
          title={dismiss}
          onClick={() => onRestored(null)}
        >
          <X size={13} aria-hidden="true" />
        </Btn>
      </div>
      {undo.isError && <ErrorNotice askAgent message={errorText} report={reportForError(undo.error)} />}
      {restored.undo && !tooLate && (
        <div className="flex">
          <Btn disabled={undo.isPending || undo.isSuccess} onClick={() => undo.mutate(restored.at)}>
            {i18nT('pages.settings.securityPanel.botsMissing.undo')}
          </Btn>
        </div>
      )}
    </>
  )
}

/** One box for both states: it shrinks from the question to the sentence that
 *  says the settings are back, and folds to nothing when it leaves, so the page
 *  below never moves in one frame. */
function BotsMissingCard({ loss, restored, onRestored }: {
  loss: BotsMissingLoss | null | undefined
  restored: BotsRestored | null
  onRestored: (restored: BotsRestored | null) => void
}) {
  const [bodyRef, bodyHeight] = useMeasuredHeight<HTMLDivElement>()
  return (
    <motion.div
      data-setting-id={BOTS_MISSING_SETTING_ID}
      data-setting-label={i18nT('components.notifications.systemNote.bots_missing_title')}
      data-testid="bots-missing-card"
      initial={false}
      // The box's own two border lines come on top of the measured body.
      animate={{ height: bodyHeight ? bodyHeight + 2 : 'auto', opacity: 1, marginBottom: 12, borderWidth: 1 }}
      exit={{ height: 0, opacity: 0, marginBottom: 0, borderWidth: 0 }}
      transition={{ duration: 0.25, ease: 'easeInOut' }}
      className={`overflow-hidden border-solid rounded-md min-w-0 transition-colors duration-[250ms] ${loss ? 'border-warn/40 bg-warn-subtle' : 'border-border bg-card'}`}
    >
      <div ref={bodyRef} className="flex flex-col gap-2 px-3 py-2.5">
        {loss && <BotsMissingDetails key={loss.at} loss={loss} onRestored={onRestored} />}
        {!loss && restored && <BotsRestoredLine restored={restored} onRestored={onRestored} />}
      </div>
    </motion.div>
  )
}

/** `restored` lives in the page: a phone moves this card when a section opens. */
export function BotsMissingCards({ restored, onRestored }: {
  restored: BotsRestored | null
  onRestored: (restored: BotsRestored | null) => void
}) {
  // `data` survives a failed refetch, so a card already shown stays shown.
  const { data, error, refetch, isFetching } = useBotsMissing()
  const readFailed = error != null && !isOwnerOnlyRefusal(error)
  const loss = data?.loss
  // A newer loss makes the old answer history.
  const newer = loss != null && restored != null && loss.at !== restored.at
  useEffect(() => { if (newer) onRestored(null) }, [newer, onRestored])
  return (
    <>
      {readFailed && (
        <ErrorNotice
          askAgent
          className="mb-3"
          message={i18nT('pages.settings.securityPanel.botsMissing.read_failed')}
          report={reportForError(error)}
          testId="bots-missing-read-error"
          footer={(
            <Btn onClick={() => void refetch()} disabled={isFetching}>
              {i18nT('pages.settings.chatPanel.retry')}
            </Btn>
          )}
        />
      )}
      <AnimatePresence initial={false}>
        {(loss || restored) && (
          <OwnerOnly key="card" action="bots_missing.resolve" askAgent>
            <BotsMissingCard loss={loss} restored={restored} onRestored={onRestored} />
          </OwnerOnly>
        )}
      </AnimatePresence>
    </>
  )
}
