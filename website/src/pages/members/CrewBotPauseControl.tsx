/** A Bot's Pause / Resume on its Profile card head, and the Schedules tab's paused line.
 *
 *  A Bot's pause IS conductor mode's Pause all with the Bot's own thread as the
 *  root: the pill calls the same routes (`.../crew-workers/pause`, `.../resume`)
 *  for the thread key, and reads the paused state from the same worker-list
 *  query (`useCrewWorkerSummary`), re-read after each press. Pause asks first,
 *  in the product's confirm dialog, saying what stops now, what waits until
 *  Resume and what the pause does not hold. A thread that is not open yet is
 *  opened first through the member thread route, as the page's own open does. */
import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Pause, Play } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { apiErrorCode } from '../../api/apiError'
import { api } from '../../api/client'
import { Btn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { useConfirm } from '../../components/ConfirmDialog'
import { crewWorkersQueryKey, useCrewWorkerSummary } from '../chat/command-center/CrewWorkerList'
import { MEMBERS_ROSTER_QUERY_KEY } from '../../api/membersQuery'

/** The quiet pill grammar of the head's Fresh start control. */
const PILL = 'gap-1.5 h-7 px-3 mt-1 rounded-full bg-bg text-[12px] text-muted hover:border-border hover:bg-bg-hover hover:text-text focus-ring'

/** Whether the Bot's thread *root* is itself paused, from the worker-list read:
 *  what its schedules and check-ins skip on (`crew_pause.root_paused`). */
export function useBotPaused(root: string): boolean {
  return useCrewWorkerSummary(root).rootPaused
}

export default function CrewBotPauseControl({ slug, threadKey, threadOpen }: {
  slug: string
  /** The Bot's thread key ('' until its first open). */
  threadKey: string
  /** The thread is open on this gateway now (the page's open answered for it). */
  threadOpen: boolean
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const { confirm, confirmDialog } = useConfirm()
  // A key the press itself opened (the thread was not open yet) wins over the
  // roster's: it is the key the pause now stands on.
  const [openedKey, setOpenedKey] = useState('')
  const root = openedKey || threadKey
  const { paused, workers, failed: readFailed } = useCrewWorkerSummary(root)
  // A failed read whose last answer did not say paused leaves the state unknown: no Pause to offer.
  const unknown = readFailed && !paused
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState<'pause' | 'resume' | 'stopping' | null>(null)
  // An app's wake turn runs on the app's session, which Pause does not stop.
  const running = (workers ?? []).filter(w => (w.pause_stops ?? w.status === 'working') && !w.woken_by).length

  const act = async (which: 'pause' | 'resume') => {
    if (which === 'pause' && !await confirm({
      title: t('pages.membersPage.bot_pause_confirm_title'),
      body: [
        t('pages.membersPage.bot_pause_confirm_now', { count: running }),
        t('pages.membersPage.bot_pause_confirm_hold'),
        t('pages.membersPage.bot_pause_confirm_not_held'),
      ].join('\n\n'),
      confirmLabel: t('pages.membersPage.bot_pause'),
      primary: true,
    })) return
    setBusy(true)
    setFailed(null)
    let key = root
    try {
      if (which === 'pause') {
        if (!threadOpen || !key) {
          key = (await api.memberThread(slug)).slot_key
          setOpenedKey(key)
        }
        await api.crewPause(key)
      } else if ((await api.crewResume(key)).failed?.length) {
        // A session the resume could not hand back stays paused, and says so.
        setFailed('resume')
      }
    } catch (e) {
      // The work of an ended credential is still being stopped: the same press works soon.
      setFailed(apiErrorCode(e) === 'still_stopping' ? 'stopping' : which)
    } finally {
      setBusy(false)
      if (key) void queryClient.invalidateQueries({ queryKey: crewWorkersQueryKey(key) })
      void queryClient.invalidateQueries({ queryKey: MEMBERS_ROSTER_QUERY_KEY })
    }
  }

  return (
    <div className="contents" data-testid="crew-profile-pause" data-paused={paused ? 'true' : undefined}>
      {/* The pill is this control's only item on the head row, one element in
          both states; "Paused" and any notice go on a full-width line below. */}
      {!unknown && (
        <Btn
          type="button"
          disabled={busy}
          aria-busy={busy || undefined}
          onClick={() => void act(paused ? 'resume' : 'pause')}
          className={PILL}
          data-testid={paused ? 'crew-profile-resume' : 'crew-profile-pause-button'}
        >
          {paused ? <Play size={12} aria-hidden="true" /> : <Pause size={12} aria-hidden="true" />}
          <span>{t(paused ? 'pages.membersPage.bot_resume' : 'pages.membersPage.bot_pause')}</span>
        </Btn>
      )}
      {(paused || unknown || failed) && (
        <div className="basis-full flex flex-col items-center gap-1.5">
          {paused && (
            <span className="inline-flex items-center gap-1 h-7 mt-1 text-[12px] font-medium crew-tone-paused" data-testid="crew-profile-paused">
              <Pause size={12} aria-hidden="true" fill="currentColor" />
              {t('pages.membersPage.bot_paused')}
            </span>
          )}
          {unknown && (
            <ErrorNotice
              variant="inline"
              askAgent
              message={t('pages.membersPage.bot_pause_state_failed')}
              testId="crew-profile-pause-read-error"
            />
          )}
          {failed && (
            <ErrorNotice
              variant="inline"
              askAgent={failed !== 'stopping'}
              message={failed === 'stopping' ? t('pages.membersPage.bot_resume_still_stopping') : t(failed === 'pause' ? 'pages.membersPage.bot_pause_failed' : 'pages.membersPage.bot_resume_failed')}
              testId="crew-profile-pause-error"
            />
          )}
        </div>
      )}
      {confirmDialog}
    </div>
  )
}

/** The Schedules tab's one muted line while the Bot is paused. */
export function CrewBotPausedLine({ threadKey }: { threadKey: string }) {
  const { t } = useTranslation()
  if (!useBotPaused(threadKey)) return null
  return (
    <p className="m-0 px-1 pb-2 text-[12px] text-muted" data-testid="crew-schedules-paused-line">
      {t('pages.membersPage.bot_paused_schedules_line')}
    </p>
  )
}
