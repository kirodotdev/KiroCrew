/**
 * The body of a skill install card: every file the install writes, its path whole
 * and what it is (a file the agent may run reads so), then how many more the card
 * does not list. The gateway builds the rows from the bundle the press installs
 * (`change_card_skill_plans`); the path is the registry's text, drawn as text.
 */
import { i18nT } from '../i18n/t'
import { fmtNumber } from '../i18n/format'
import type { Card, CardChange } from '../api/cards'
import { CardRow, type KindBodyProps } from './kindBodies'

/** The `field` of one file row (`change_card_skill_plans.FILE_FIELD`). */
export const SKILL_FILE_FIELD = 'skill_file'
/** The `field` of the count of files the card leaves unlisted. */
export const SKILL_MORE_FILES_FIELD = 'skill_more_files'

/** The rows this body draws, which the shared change list leaves out. */
export const SKILL_BODY_FIELDS: ReadonlySet<string> = new Set([SKILL_FILE_FIELD, SKILL_MORE_FILES_FIELD])

/** A file row's code (`FILE_ADDED_RUNS_CODE`) for a file the agent may run. */
const RUNS_CODE = 'added_runs_code'

const TAG = 'inline-flex shrink-0 items-center rounded px-1.5 text-[12px] leading-5'

function FileTag({ row }: { row: CardChange }) {
  return row.after === RUNS_CODE
    ? <span className={`${TAG} bg-warn-subtle text-text`} data-testid="skill-card-file-tag" data-runs-code="">{i18nT('components.changeCards.file_added_runs_code')}</span>
    : <span className={`${TAG} bg-bg-hover text-muted`} data-testid="skill-card-file-tag">{i18nT('components.changeCards.file_added')}</span>
}

function moreCount(card: Pick<Card, 'changes'>): number {
  const row = card.changes.find(c => c.field === SKILL_MORE_FILES_FIELD)
  const n = Number(row?.after)
  return Number.isFinite(n) && n > 0 ? n : 0
}

export function SkillFilesBody({ card }: KindBodyProps) {
  const files = card.changes.filter(c => c.field === SKILL_FILE_FIELD)
  const more = moreCount(card)
  if (!files.length) return null
  return (
    <CardRow label={i18nT('components.changeCards.skill_files_heading')} testId="skill-card-files">
      <ul className="m-0 list-none p-0" data-testid="skill-card-file-list">
        {files.map(row => (
          <li key={row.label} className="mb-1 flex flex-wrap items-baseline gap-x-2 last:mb-0">
            <code className="min-w-0 text-[12px] font-medium [overflow-wrap:anywhere]" data-testid="skill-card-file-path">{row.label}</code>
            <FileTag row={row} />
          </li>
        ))}
      </ul>
      {more > 0 && (
        <p className="m-0 mt-1 text-[12px] leading-4 text-muted" data-testid="skill-card-more-files">
          {i18nT('components.changeCards.skill_more_files', { formatted: fmtNumber(more) })}
        </p>
      )}
    </CardRow>
  )
}
