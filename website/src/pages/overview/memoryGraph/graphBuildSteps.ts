import type { GraphBuildPhase, GraphOverview } from '../../../api/client/memory'
import { fmtNumber, fmtPercentFloor } from '../../../i18n/format'
import { i18nT } from '../../../i18n/t'
import type { GraphLoadSteps } from './GraphLoading'

/** The phases of a layout build, in the order the server runs them
 *  (memory_graph_progress.PHASES). */
export const BUILD_PHASES: readonly GraphBuildPhase[] = ['load', 'read', 'group', 'name', 'link', 'save', 'titles']

const PHASE_KEY: Record<GraphBuildPhase, string> = {
  load: 'pages.overview.memoryGraphTab.build_phase_load',
  read: 'pages.overview.memoryGraphTab.build_phase_read',
  group: 'pages.overview.memoryGraphTab.build_phase_group',
  name: 'pages.overview.memoryGraphTab.build_phase_name',
  link: 'pages.overview.memoryGraphTab.build_phase_link',
  save: 'pages.overview.memoryGraphTab.build_phase_save',
  titles: 'pages.overview.memoryGraphTab.build_phase_titles',
}

/**
 * How a counted phase's count is shown, so that it is true as written and
 * never restarts inside the phase:
 * - `count`: one pass over memories (links: vector rows; saving: nodes
 *   written), shown as `done of total`;
 * - `percent`: row reads over several passes (reading: three; naming: rows
 *   then topics; titles: texts then redactions), so only their share is
 *   true: the stage's own percent, cut down, so 100 % shows only when whole;
 * - `none`: the load counts the redaction chain's files, not memories, and
 *   its import is most of it: shown as running, with no number.
 * Grouping has no count at all.
 */
const COUNT_FORM: Record<GraphBuildPhase, 'count' | 'percent' | 'none'> = {
  load: 'none', read: 'percent', group: 'none', name: 'percent', link: 'count', save: 'count', titles: 'percent',
}

/** The steps a `building` overview reports, or null when it reports none (an
 *  older gateway, Windows, or the poll before the build's first write). */
export function graphBuildSteps(o: GraphOverview | undefined): GraphLoadSteps | null {
  if (o?.status !== 'building' || !o.phase || !BUILD_PHASES.includes(o.phase)) return null
  const current = BUILD_PHASES.indexOf(o.phase)
  const { done, total, rows } = o
  const counted = typeof done === 'number' && typeof total === 'number' && total > 0 && done <= total
  const form = COUNT_FORM[o.phase]
  const count = !counted || form === 'none' ? undefined
    : form === 'count' ? i18nT('pages.overview.memoryGraphTab.build_count', { done: fmtNumber(done), total: fmtNumber(total) })
      : fmtPercentFloor(done / total, 0)
  return {
    // The row count is known once the read begins; before that, the loading line.
    title: typeof rows === 'number' && rows > 0
      ? i18nT('pages.overview.memoryGraphTab.build_title', { count: rows, formatted: fmtNumber(rows) })
      : i18nT('pages.overview.memoryGraphTab.loading_graph_data'),
    current: i18nT(PHASE_KEY[o.phase]),
    stages: BUILD_PHASES.map((phase, i) => ({
      id: phase,
      label: i18nT(PHASE_KEY[phase]),
      state: i < current ? 'done' : i === current ? 'current' : 'todo',
      count: i === current ? count : undefined,
    })),
  }
}
