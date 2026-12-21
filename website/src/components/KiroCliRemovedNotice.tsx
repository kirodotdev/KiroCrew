import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'

import { api, type KasBundleStatus } from '../api/client'
import { i18nT } from '../i18n/t'
import ErrorNotice from './ErrorNotice'
import { Btn } from './ui'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from './ui/dialog'

/** Same cache entry the engine notice and the Agent Harness engine card read. */
const STATUS_QUERY_KEY = ['kas-bundle'] as const
const AGENT_HARNESS_PATH = '/settings/agent'

/**
 * The one-time notice that this release no longer uses Kiro CLI: Kiro Crew runs its
 * own bundled Kiro Agent engine, and a saved Kiro CLI choice now runs on it. The
 * gateway decides who sees it (`kiro_cli_removed_notice` on `GET /api/kas-bundle`:
 * the machine owner of an install with a saved Kiro CLI choice, until the owner
 * closes it once for the whole install). See the
 * the-kiro-cli-removal-is-announced-once-per-install entry in docs/decisions.
 *
 * Shown only once first run is done on this host (`firstRunDone`) and while no
 * first-run chapter is open (`chapterOpen`), so a first run, a replay of it and
 * the importer opened from Settings all keep it hidden until they close; nothing
 * is dismissed for them. Only the owner's own close (Got it, the settings button,
 * Escape) dismisses it, and the dialog closes once the gateway saved that. After a
 * failed save it shows the error with a retry and the agent hand-off, and any other
 * close (or the hand-off) closes it for this visit only, so it shows again later.
 */
export default function KiroCliRemovedNotice({ firstRunDone, chapterOpen }: {
  firstRunDone: boolean
  chapterOpen: boolean
}) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const [closed, setClosed] = useState(false)
  const gotIt = useRef<HTMLButtonElement>(null)
  const statusQuery = useQuery<KasBundleStatus>({
    queryKey: STATUS_QUERY_KEY,
    queryFn: () => api.kasBundleStatus(),
    retry: false,
  })
  const dismissMut = useMutation({
    mutationFn: () => api.kiroCliRemovedNoticeDismiss(),
    onSuccess: () => {
      qc.setQueryData<KasBundleStatus | undefined>(STATUS_QUERY_KEY, prev =>
        prev ? { ...prev, kiro_cli_removed_notice: false } : prev)
    },
  })
  const pending = statusQuery.data?.kiro_cli_removed_notice === true
  const open = firstRunDone && !chapterOpen && pending && !closed
  // The first close saves the dismissal and closes once the gateway saved it. After a
  // failed save the notice never traps the owner: Escape, the close button and the
  // settings button close it for this visit without recording a dismissal (it shows
  // again next time), while the primary button retries the save.
  const closeForNow = (then?: () => void) => {
    setClosed(true)
    then?.()
  }
  const close = (then?: () => void) => {
    if (dismissMut.isPending) return
    if (dismissMut.isError) {
      closeForNow(then)
      return
    }
    save(then)
  }
  const save = (then?: () => void) => {
    if (dismissMut.isPending) return
    dismissMut.mutate(undefined, {
      onSuccess: () => {
        setClosed(true)
        then?.()
      },
    })
  }

  return (
    <Dialog open={open} onOpenChange={next => { if (!next) close() }}>
      <DialogContent
        maxWidth={480}
        aria-describedby="kiro-cli-removed-notice-desc"
        data-testid="kiro-cli-removed-notice"
        // "Got it" is the expected answer, so it takes the first focus.
        onOpenAutoFocus={event => { event.preventDefault(); gotIt.current?.focus() }}
      >
        <DialogHeader>
          <DialogTitle>{i18nT('components.kiroCliRemovedNotice.title')}</DialogTitle>
        </DialogHeader>
        <DialogBody>
          <div className="flex flex-col gap-2">
            <DialogDescription id="kiro-cli-removed-notice-desc">
              {i18nT('components.kiroCliRemovedNotice.engine')}
            </DialogDescription>
            <DialogDescription>
              {i18nT('components.kiroCliRemovedNotice.setup')}
            </DialogDescription>
            {/* Windows has no Kiro Crew OS sandbox backend: said plainly, for every reader. */}
            <DialogDescription>
              {i18nT('components.kiroCliRemovedNotice.windows')}
            </DialogDescription>
            {dismissMut.isError && (
              <ErrorNotice
                message={i18nT('components.kiroCliRemovedNotice.dismiss_failed')}
                askAgent
                onHandoff={() => closeForNow()}
                testId="kiro-cli-removed-notice-error"
              />
            )}
          </div>
        </DialogBody>
        <DialogFooter>
          <div className="flex w-full items-center justify-between gap-2">
            <Btn
              type="button"
              onClick={() => close(() => navigate(AGENT_HARNESS_PATH))}
              data-testid="kiro-cli-removed-notice-settings"
            >
              {i18nT('components.kiroCliRemovedNotice.open_settings')}
            </Btn>
            <Btn
              ref={gotIt}
              type="button"
              primary
              busy={dismissMut.isPending}
              onClick={() => save()}
              data-testid="kiro-cli-removed-notice-ok"
            >
              {dismissMut.isError
                ? i18nT('components.kiroCliRemovedNotice.retry')
                : i18nT('components.kiroCliRemovedNotice.got_it')}
            </Btn>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
