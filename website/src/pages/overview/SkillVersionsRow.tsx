import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { History, Loader2, RotateCcw } from 'lucide-react'
import { ApiError } from '../../api/apiError'
import { api, type SkillVersionDetail, type SkillVersionsResponse } from '../../api/client'
import DiffBlock from '../../components/DiffBlock'
import ErrorNotice from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'
import { MORE_BELOW_MASK } from '../../components/ModelEffortDropdown'
import StatusNotice from '../../components/StatusNotice'
import { Badge, Btn } from '../../components/ui'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
import { fmtDateTime, fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import type { Skill } from '../../types'
import { parseErrorCode, reportForError } from '../../utils/errorReport'

/** Only a learned skill (`auto/<slug>`, one segment) in the Kiro Crew skills
 *  folder keeps saved versions: an approved update saves the text it replaces
 *  there. A nested skill such as `auto/team/x` is not one. */
const keepsSavedVersions = (s: Skill) =>
  s.source === 'kirocrew' && s.owned !== false && /^auto\/[^/]+$/.test(s.key)

const versionNumber = (version: number) => fmtNumber(version, { useGrouping: false })

/** The refusal of a restore whose skill or saved copy changed after its diff was read:
 *  the one failure where looking again and pressing Restore can work. */
const isContentConflict = (error: unknown) =>
  error instanceof ApiError && parseErrorCode(error.body) === 'content_conflict'

/** The saved versions of a learned skill, on its page: the summary names the
 *  live version, each row shows until when that text was live, and opening it
 *  shows the diff its restore writes beside a Restore button, or says that its
 *  text is live now.
 *
 *  Renders nothing for any other skill, and for a learned skill with no saved
 *  version and no restore notice to show. A restore saves the current text as a
 *  new version first, so its undo is the newest row's Restore. */
export default function SkillVersionsRow({ skill }: { skill: Skill }) {
  const shown = keepsSavedVersions(skill)
  const { data, error, isError } = useQuery<SkillVersionsResponse | null>({
    queryKey: ['skill-versions', skill.key],
    // Defensive call: suites that partial-mock the api client leave a newly
    // added method undefined on a mount-time fetch.
    queryFn: () => Promise.resolve(api.skillVersions?.(skill.key)).then(r => r ?? null),
    enabled: shown,
    staleTime: 0,
  })
  // Capped so the skill's files stay in view; an opened row grows the list
  // inside the cap, so the fade follows the content, not the box.
  const [attachList, listEdges, , attachListContent] = useScrollEdgesY<HTMLDivElement>()
  // Held here and drawn above every state of the list, not in a version's row:
  // the next list read can drop that row (the list shows the 20 newest, and an
  // approved update in another tab can prune it), fail, or come back empty.
  const [outcome, setOutcome] = useState<RestoreOutcome | null>(null)
  // The pressed Restore leaves with the next read (its text is live now, or its
  // row left the list), so the notice takes the focus instead of the page body.
  const noticeRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (outcome) noticeRef.current?.focus()
  }, [outcome])
  if (!shown) return null
  const versions = data?.versions ?? []
  const listed = !isError && !!data && versions.length > 0
  if (!outcome && !isError && !listed) return null
  return (
    <div className="px-4 py-2.5 border-b border-border shrink-0">
      {outcome && (
        <div ref={noticeRef} tabIndex={-1} className="mb-2">
          {outcome.kind === 'restored' ? (
            <StatusNotice
              tone="info"
              message={i18nT('pages.overview.skillsTab.restore_version_done', {
                version: versionNumber(outcome.version),
                live: versionNumber(outcome.live),
                saved_as: versionNumber(outcome.savedAs),
              })}
              onDismiss={() => setOutcome(null)}
              testId="skill-version-restored"
            />
          ) : (
            <ErrorNotice
              variant="inline"
              message={isContentConflict(outcome.error)
                ? i18nT('pages.overview.skillsTab.restore_version_conflict', {
                  version: versionNumber(outcome.version),
                })
                : i18nT('pages.overview.skillsTab.restore_version_failed', {
                  version: versionNumber(outcome.version),
                })}
              report={reportForError(outcome.error)}
              askAgent
              onDismiss={() => setOutcome(null)}
              testId="skill-version-restore-failure"
            />
          )}
        </div>
      )}
      {isError ? (
        <ErrorNotice
          variant="inline"
          message={i18nT('pages.overview.skillsTab.versions_load_failed')}
          report={reportForError(error)}
          askAgent
          testId="skill-versions-load-failure"
        />
      ) : listed && (
        <details data-testid="skill-versions">
          <summary className="cursor-pointer select-none text-[13px] text-text">
            <span className="inline-flex items-center gap-2 align-middle">
              <History size={14} className="lucide-inline" />
              {i18nT('pages.overview.skillsTab.versions')}
              <Badge variant="muted">{fmtNumber(versions.length)}</Badge>
              <span className="text-[12px] text-muted">
                {i18nT('pages.overview.skillsTab.versions_live', { version: versionNumber(data.current_version) })}
              </span>
            </span>
          </summary>
          <div
            ref={attachList}
            className={`mt-2 max-h-[45vh] overflow-y-auto ${listEdges.bottom ? MORE_BELOW_MASK : ''}`}
          >
            <ul ref={attachListContent} className="flex flex-col gap-1">
              {versions.map(v => (
                <SavedVersion
                  key={v.version}
                  skillKey={skill.key}
                  version={v.version}
                  savedAt={v.saved_at}
                  onOutcome={setOutcome}
                />
              ))}
            </ul>
          </div>
        </details>
      )}
    </div>
  )
}

/** What the last restore on this skill did, for the notice above the list. */
type RestoreOutcome =
  | { kind: 'restored'; version: number; live: number; savedAs: number }
  | { kind: 'failed'; version: number; error: unknown }

function SavedVersion({
  skillKey,
  version,
  savedAt,
  onOutcome,
}: {
  skillKey: string
  version: number
  savedAt: string
  onOutcome: (outcome: RestoreOutcome | null) => void
}) {
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const [restoring, setRestoring] = useState(false)
  // Read each time the row opens: an agent can rewrite SKILL.md with no push, and
  // the diff must start from the text a restore would replace.
  const detail = useQuery<SkillVersionDetail>({
    queryKey: ['skill-version', skillKey, version],
    queryFn: () => api.skillVersion(skillKey, version),
    enabled: open,
    staleTime: 0,
  })
  // Capped so Restore stays in view under a long diff, with the fade on while
  // lines sit below the fold.
  const [attachDiff, diffEdges, , attachDiffContent] = useScrollEdgesY<HTMLDivElement>()

  const restore = async () => {
    const read = detail.data
    if (!read || restoring) return
    setRestoring(true)
    onOutcome(null)
    try {
      const done = await api.restoreSkillVersion(skillKey, version, read)
      onOutcome({ kind: 'restored', version, live: done.version, savedAs: done.saved_as })
    } catch (err) {
      onOutcome({ kind: 'failed', version, error: err })
    }
    // Either way, read again what shows this skill's text: after a refusal the
    // skill most often changed since the diff was read. A pending update's diff
    // and the overlap check start from the live text too.
    await Promise.all(
      [
        ['skill-versions', skillKey],
        ['skill-version', skillKey],
        ['skill-file', skillKey],
        ['skill-tree', skillKey],
        ['skill-detail', skillKey],
        ['skills'],
        ['skills-pending-detail'],
        ['skills-audit'],
      ].map(queryKey => qc.invalidateQueries({ queryKey })),
    )
    setRestoring(false)
  }

  return (
    <li>
      <details onToggle={e => setOpen(e.currentTarget.open)}>
        <summary className="cursor-pointer select-none text-[12px] py-0.5">
          <span className="font-mono text-text">
            {i18nT('pages.overview.skillsTab.version_label', { version: versionNumber(version) })}
          </span>
          <span className="text-muted ml-2">
            {i18nT('pages.overview.skillsTab.version_live_until', { date: fmtDateTime(savedAt) })}
          </span>
        </summary>
        {open && (
          <div className="mt-1.5 mb-2 flex flex-col gap-2">
            {detail.isError ? (
              <ErrorNotice
                variant="inline"
                message={i18nT('pages.overview.skillsTab.version_load_failed')}
                report={reportForError(detail.error)}
                askAgent
                testId="skill-version-load-failure"
              />
            ) : !detail.data ? (
              <Loader2 size={14} className="animate-spin text-accent" />
            ) : detail.data.live ? (
              // No diff: it would target a new version that no control here can write.
              <p className="m-0 text-[12px] text-muted" data-testid="skill-version-is-live">
                {i18nT('pages.overview.skillsTab.version_is_live')}
              </p>
            ) : (
              <>
                <div
                  ref={attachDiff}
                  className={`max-h-64 overflow-auto ${diffEdges.bottom ? MORE_BELOW_MASK : ''}`}
                >
                  <div ref={attachDiffContent}>
                    <DiffBlock code={detail.data.diff} complete escapeHidden />
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <span className="inline-flex items-center gap-1">
                    <Btn busy={restoring} onClick={() => { void restore() }}>
                      <RotateCcw size={13} className="lucide-inline" />
                      {i18nT('pages.overview.skillsTab.restore_version', { version: versionNumber(version) })}
                    </Btn>
                    <InfoTip text={i18nT('pages.overview.skillsTab.restore_version_hint')} />
                  </span>
                  {/* An approved update can replace scripts/ too; this text alone goes back. */}
                  {detail.data.has_scripts && (
                    <span className="text-[12px] text-muted" data-testid="skill-version-scripts-note">
                      {i18nT('pages.overview.skillsTab.restore_version_scripts')}
                    </span>
                  )}
                </div>
              </>
            )}
          </div>
        )}
      </details>
    </li>
  )
}
