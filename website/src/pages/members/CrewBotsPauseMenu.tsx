/** The Bots page count line's Pause bots… / Resume bots… menu and its dialog.
 *
 *  One quiet trigger for the owner, its Pause icon beside the visible text
 *  "Pause or resume bots", offered while the listed Bots (the page's
 *  `shownMembers`) hold one to pause or one to resume. Each item opens a
 *  checklist of the listed Bots in the page's order, each one's state from a
 *  fresh roster read, and the press runs the profile
 *  card's own calls one Bot at a time, in list order: Pause opens each ticked
 *  Bot's thread first and pauses the key it answers (a slug whose thread belongs
 *  to another Bot is not paused), Resume resumes the row's thread key. The
 *  dialog is the confirmation, cannot be closed while the run goes, and ends
 *  naming each Bot by its outcome. */
import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Loader2, Pause } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { api, type MemberRosterRow } from '../../api/client'
import { MEMBERS_ROSTER_QUERY_KEY } from '../../api/membersQuery'
import { crewDisplayName } from '../../components/AgentSelector'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn, Checkbox } from '../../components/ui'
import { Dialog, DialogBody, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '../../components/ui/dialog'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '../../components/ui/dropdown-menu'
import { useMenuOpensDialog } from '../../hooks/useMenuOpensDialog'
import { useViewerIsNotOwner } from '../../hooks/sharedCrew/useSharedCrew'
import { fmtList } from '../../i18n/format'
import { crewWorkersQueryKey } from '../chat/command-center/CrewWorkerList'

type Which = 'pause' | 'resume'
/** `finishing`: paused, but a turn the stop could not end is still running. */
type Outcome = 'done' | 'finishing' | 'failed'

export default function CrewBotsPauseMenu({ members, hidden = false }: {
  /** The Bots the page lists (`shownMembers`), in the order its list draws them. */
  members: MemberRosterRow[]
  /** The count line reads a dash: no trigger, but an open dialog stays to its end. */
  hidden?: boolean
}) {
  const { t } = useTranslation()
  const { owner } = useViewerIsNotOwner()
  const [which, setWhich] = useState<Which | null>(null)
  const menuLayer = useMenuOpensDialog()
  const showTrigger = !!owner && members.length > 0 && !hidden
  if (!showTrigger && !which) return null
  const label = t('pages.membersPage.bots_pause_menu_label')
  return (
    <>
      {showTrigger && (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button
              type="button"
              className="flex items-center gap-1 min-w-0 h-6 -my-1 px-1.5 rounded-md bg-transparent border-none text-muted hover:text-text hover:bg-bg-hover cursor-pointer data-[state=open]:bg-bg-hover data-[state=open]:text-text focus-ring"
              // The visible text is the name; the title reads it whole when it is truncated.
              title={label}
              onPointerDown={menuLayer.rememberOpener}
              onKeyDown={menuLayer.rememberOpener}
              onClick={menuLayer.rememberOpener}
              data-testid="bots-pause-menu"
            >
              <Pause size={13} aria-hidden="true" className="shrink-0" />
              <span className="min-w-0 truncate">{label}</span>
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" onCloseAutoFocus={menuLayer.onCloseAutoFocus} data-testid="bots-pause-menu-content">
            {members.some(m => !m.paused) && (
              <DropdownMenuItem onSelect={() => menuLayer.openLayer(() => setWhich('pause'))} data-testid="bots-pause-open">
                {t('pages.membersPage.bots_pause_menu')}
              </DropdownMenuItem>
            )}
            {members.some(m => m.paused) && (
              <DropdownMenuItem onSelect={() => menuLayer.openLayer(() => setWhich('resume'))} data-testid="bots-resume-open">
                {t('pages.membersPage.bots_resume_menu')}
              </DropdownMenuItem>
            )}
          </DropdownMenuContent>
        </DropdownMenu>
      )}
      {which && <BotsPauseDialog which={which} listed={members} onClose={() => setWhich(null)} onCloseAutoFocus={menuLayer.onDialogCloseAutoFocus} />}
    </>
  )
}

function BotsPauseDialog({ which, listed, onClose, onCloseAutoFocus }: {
  which: Which
  listed: MemberRosterRow[]
  onClose: () => void
  onCloseAutoFocus: (e: Event) => void
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  // A fresh read each time the dialog opens: the list is what the gateway says now.
  const read = useQuery({
    queryKey: ['members-roster-bulk-pause', which],
    queryFn: async () => (await api.members()).members,
    staleTime: 0,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
  })
  const [ticked, setTicked] = useState<ReadonlySet<string>>(new Set())
  const [running, setRunning] = useState(false)
  const [outcomes, setOutcomes] = useState<Record<string, Outcome> | null>(null)
  // Taken when the run starts, so a re-read meanwhile (a reconnect) cannot change the list or the result.
  const [frozen, setFrozen] = useState<MemberRosterRow[] | null>(null)
  // In the page's order (`listed`), each Bot's state from the read; one the read no longer has is dropped.
  const fresh = new Map((read.data ?? []).map(m => [m.name, m]))
  const rows = frozen ?? listed.flatMap(l => {
    const m = fresh.get(l.name)
    return m && (which === 'pause' ? !m.paused : !!m.paused) ? [m] : []
  })
  const chosen = rows.filter(m => ticked.has(m.name))
  const done = outcomes !== null && !running

  const toggle = (name: string) => setTicked(prev => {
    const next = new Set(prev)
    if (!next.delete(name)) next.add(name)
    return next
  })

  const run = async () => {
    setRunning(true)
    setFrozen(rows)
    const out: Record<string, Outcome> = {}
    setOutcomes({})
    for (const m of chosen) {
      let outcome: Outcome = 'failed'
      let key = ''
      try {
        if (which === 'pause') {
          // Opened first for every Bot: a closed thread with a saved key answers 404.
          const opened = await api.memberThread(m.slug)
          if (opened.member === m.name) {
            key = opened.slot_key
            outcome = (await api.crewPause(key)).not_stopped?.length ? 'finishing' : 'done'
          }
        } else {
          key = m.slot_key
          // An answer still `paused` holds a turn the hand-back could not continue.
          const answer = await api.crewResume(key)
          outcome = answer.failed?.length || answer.paused ? 'failed' : 'done'
        }
      } catch {
        outcome = 'failed'
      }
      if (key) void queryClient.invalidateQueries({ queryKey: crewWorkersQueryKey(key) })
      out[m.name] = outcome
      setOutcomes({ ...out })
    }
    void queryClient.invalidateQueries({ queryKey: MEMBERS_ROSTER_QUERY_KEY })
    setRunning(false)
  }

  const namesWith = (o: Outcome) => fmtList(chosen.filter(m => outcomes?.[m.name] === o).map(m => crewDisplayName(m)))
  const resultLine = (o: Outcome, names: string) => which === 'resume'
    ? t(o === 'done' ? 'pages.membersPage.bots_resume_result_done' : 'pages.membersPage.bots_resume_result_failed', { names })
    : o === 'done'
      ? t('pages.membersPage.bots_pause_result_done', { names })
      : o === 'finishing'
        ? t('pages.membersPage.bots_pause_result_finishing', { names })
        : t('pages.membersPage.bots_pause_result_failed', { names })
  const n = chosen.length
  const empty = read.isSuccess && rows.length === 0
  const closeOnly = done || empty
  return (
    <Dialog open onOpenChange={open => { if (!open && !running) onClose() }}>
      <DialogContent maxWidth={440} onCloseAutoFocus={onCloseAutoFocus} data-testid="bots-pause-dialog" data-which={which}>
        <DialogHeader>
          <DialogTitle>{t(which === 'pause' ? 'pages.membersPage.bots_pause_title' : 'pages.membersPage.bots_resume_title')}</DialogTitle>
        </DialogHeader>
        <DialogBody>
          <div className="flex flex-col gap-3 text-[13px]">
            {read.isPending && <p className="m-0 text-muted" data-testid="bots-pause-loading">{t('pages.membersPage.bots_pause_loading')}</p>}
            {read.isError && (
              <ErrorNotice variant="inline" askAgent message={t('pages.membersPage.bots_pause_read_failed')} testId="bots-pause-read-error" />
            )}
            {empty && (
              <p className="m-0 text-muted" data-testid="bots-pause-empty">
                {t(which === 'pause' ? 'pages.membersPage.bots_pause_empty' : 'pages.membersPage.bots_resume_empty')}
              </p>
            )}
            {done && (
              <div className="flex flex-col gap-1" data-testid="bots-pause-result" role="status">
                {(['done', 'finishing'] as const).map(o => namesWith(o) && (
                  <p key={o} className="m-0" data-testid={`bots-pause-result-${o}`}>{resultLine(o, namesWith(o))}</p>
                ))}
              </div>
            )}
            {done && namesWith('failed') && (
              <ErrorNotice variant="inline" askAgent message={resultLine('failed', namesWith('failed'))} testId="bots-pause-result-failed" />
            )}
            {!done && rows.length > 0 && (
              <>
                <div className="flex flex-col gap-1.5 text-muted" data-testid="bots-pause-lines">
                  {which === 'pause' ? (
                    <>
                      <p className="m-0">{t('pages.membersPage.bots_pause_line_now', { count: n })}</p>
                      <p className="m-0">{t('pages.membersPage.bots_pause_line_hold', { count: n })}</p>
                      <p className="m-0">{t('pages.membersPage.bots_pause_line_not_held', { count: n })}</p>
                    </>
                  ) : <p className="m-0">{t('pages.membersPage.bots_resume_line', { count: n })}</p>}
                </div>
                <ul className="m-0 p-0 list-none flex flex-col border border-border rounded-md divide-y divide-border">
                  <li className="px-3 py-2">
                    <label className="flex items-center gap-2 cursor-pointer">
                      <Checkbox
                        checked={n === rows.length}
                        disabled={running}
                        onChange={() => setTicked(n === rows.length ? new Set() : new Set(rows.map(m => m.name)))}
                        data-testid="bots-pause-select-all"
                      />
                      <span className="font-medium">{t('pages.membersPage.bots_pause_select_all')}</span>
                    </label>
                  </li>
                  {rows.map(m => {
                    const busy = running && ticked.has(m.name) && !outcomes?.[m.name]
                    return (
                      <li key={m.name} className="px-3 py-2" aria-busy={busy || undefined} data-testid={`bots-pause-row-${m.slug}`}>
                        <label className="flex items-center gap-2 cursor-pointer min-w-0">
                          <Checkbox checked={ticked.has(m.name)} disabled={running} onChange={() => toggle(m.name)} />
                          <span className="truncate min-w-0 flex-1">{crewDisplayName(m)}</span>
                          {busy && (
                            <span className="inline-flex items-center gap-1 shrink-0 text-muted text-[12px]">
                              <Loader2 size={12} className="animate-spin" aria-hidden="true" />
                              {t(which === 'pause' ? 'pages.membersPage.bots_pause_row_busy' : 'pages.membersPage.bots_resume_row_busy')}
                            </span>
                          )}
                        </label>
                      </li>
                    )
                  })}
                </ul>
              </>
            )}
          </div>
        </DialogBody>
        <DialogFooter>
          {closeOnly ? (
            <Btn type="button" onClick={onClose} data-testid="bots-pause-close">{t('pages.membersPage.close')}</Btn>
          ) : (
            <>
              <Btn type="button" onClick={onClose} disabled={running} data-testid="bots-pause-cancel">{t('pages.membersPage.cancel')}</Btn>
              {!read.isError && (
                <Btn
                  type="button"
                  primary
                  disabled={running || n === 0}
                  aria-busy={running || undefined}
                  onClick={() => void run()}
                  data-testid="bots-pause-run"
                >
                  {t(which === 'pause' ? 'pages.membersPage.bots_pause_action' : 'pages.membersPage.bots_resume_action', { count: n })}
                </Btn>
              )}
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
