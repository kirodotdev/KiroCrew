/**
 * The body of the SDK's `SessionChanges`, behind its lazy boundary: the chat's
 * "Edited" list beside the diff of the file picked in it. The client both read
 * through is the one `SessionChanges` put in context (see ./SessionChanges).
 */
import { useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { Diff } from 'lucide-react'
import DiffPanel from '../components/DiffPanel'
import ErrorNotice from '../components/ErrorNotice'
import { ContentSkeleton, EmptyState } from '../components/ui'
import SessionFilesList, { useSessionFiles } from '../pages/chat/SessionFilesList'
import { DASHBOARD_SESSION_FILES_CLIENT, isSnapshotBackedDiff, useSessionFilesClient } from '../pages/chat/sessionFilesClient'
import PagedFileDiff from '../components/largeDiff/PagedFileDiff'
import { i18nT } from '../i18n/t'
import { reportForError } from '../utils/errorReport'
import { pathBasename } from '../utils/pathBasename'

function FileDiff({ slot, path, changedAt }: { slot: string; path: string; changedAt: string }) {
  const client = useSessionFilesClient()
  // The dashboard itself (no app client in context) reads the chat's edit from
  // the gateway's diff routes against the recorded snapshot, so an edit of any
  // size shows whole. An app's scoped transport cannot reach those owner-only
  // routes, so it keeps the recorded pair.
  if (client === DASHBOARD_SESSION_FILES_CLIENT) {
    // `change` puts the edit's time in the summary's query key, so a newer
    // edit never reuses the earlier one's cached summary on a remount. A change
    // with no whole sides on record (a large edit kept only as windows around
    // it) shows its recorded pair, or the notice when it has none.
    return (
      <PagedFileDiff
        key={changedAt}
        path={path}
        slot={slot}
        change={changedAt}
        initialBase="snapshot"
        recorded={notice => <RecordedFileDiff slot={slot} path={path} changedAt={changedAt} unavailable={notice} />}
        className="flex-1"
      />
    )
  }
  return <RecordedFileDiff slot={slot} path={path} changedAt={changedAt} />
}

function RecordedFileDiff({ slot, path, changedAt, unavailable }: {
  slot: string
  path: string
  changedAt: string
  /** Shown in place of the empty state when the record holds no pair. */
  unavailable?: ReactNode
}) {
  const { t } = useTranslation()
  const client = useSessionFilesClient()
  // The change time is in the key, so a newer edit to the file reads its diff again.
  const { data, error, isPending } = useQuery({
    queryKey: ['session-file-diff', slot, path, changedAt],
    queryFn: () => client.sessionFileDiff(slot, path),
    retry: false,
    staleTime: Infinity,
  })
  if (isPending) return <ContentSkeleton rows={6} />
  if (error) {
    return (
      <div className="px-3 py-3">
        <ErrorNotice
          variant="inline"
          className="whitespace-normal max-w-full"
          // The file name is stored text: i18nT keeps it out of i18next's parser.
          message={i18nT('pages.chat.filesHome.edited_diff_failed', { name: pathBasename(path) || path })}
          report={reportForError(error)}
          askAgent
          testId="app-session-changes-diff-error"
        />
      </div>
    )
  }
  // A change held as stored whole sides is read only through the owner-only
  // paged routes this client cannot reach. The excerpt windows the record keeps
  // beside them still show the edit; an empty pair beside them is no text at all.
  if (!data.available || (isSnapshotBackedDiff(data) && !data.before && !data.after)) {
    if (unavailable) return <>{unavailable}</>
    return (
      <EmptyState
        icon={<Diff size={22} />}
        title={t('appSdk.sessionChanges.diff_unavailable')}
        testId="app-session-changes-diff-unavailable"
      />
    )
  }
  return <DiffPanel filePath={path} original={data.before} modified={data.after} />
}

export default function SessionChangesBody({ slot, projectDir, active, diffRefusal }: {
  slot: string
  projectDir: string
  active: boolean
  /** Shown in the diff's place when the app may not read diffs. */
  diffRefusal: ReactNode
}) {
  const { t } = useTranslation()
  // Held with its slot, so a pick never outlives the chat it was made in.
  const [picked, setPicked] = useState<{ slot: string; path: string } | null>(null)
  // The list's own query: the same key, so this reads its cache and sends nothing more.
  const { data } = useSessionFiles(slot, active)
  const path = picked?.slot === slot ? picked.path : ''
  const files = Array.isArray(data?.files) ? data.files : []
  const changedAt = files.find(f => f.path === path)?.ts ?? ''

  let pane: ReactNode
  if (!path) {
    pane = <EmptyState icon={<Diff size={22} />} title={t('appSdk.sessionChanges.pick_a_file')} testId="app-session-changes-none" />
  } else if (diffRefusal) {
    pane = <div className="px-3 py-3">{diffRefusal}</div>
  } else {
    pane = <FileDiff slot={slot} path={path} changedAt={changedAt} />
  }

  return (
    <div className="w-full h-full min-h-0 flex flex-col md:flex-row" data-testid="app-session-changes">
      {/* Stacked on a narrow page, the list scrolls within its share so a long
          one never pushes the diff out of view. */}
      <div className="min-h-0 max-h-[40%] md:max-h-none flex flex-col border-b md:border-b-0 md:border-r border-border md:w-[300px] md:shrink-0">
        <SessionFilesList
          slot={slot}
          projectDir={projectDir}
          active={active}
          onFileOpen={filePath => setPicked({ slot, path: filePath })}
        />
      </div>
      <div className="flex-1 min-w-0 min-h-0 flex flex-col" data-testid="app-session-changes-diff">{pane}</div>
    </div>
  )
}
