/**
 * The Task Runner's Workflows tab, shown beside Compose, From Spec and From
 * YAML when Kiro Agent owns workflows: pick a project and a KAS recipe, fill
 * its inputs, launch it into a chat, and follow the project's runs, grouped by
 * status as a chat's Workflows tab groups its own (`KasRunSections.tsx`), one
 * card per run (`KasTaskRunnerRuns.tsx`). The Task Runner's own modes are
 * untouched.
 *
 * The tab's state (the project, its runs, the selected card) lives in the
 * page through `useKasTaskRunnerWorkflows`, because the page's run rail lists
 * the same runs beside the Task Runner's own (`KasTaskRunnerRailRow`), and a
 * pick there opens this tab on the run's card.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Workflow } from 'lucide-react'

import type { KasRunRow } from '../../../api/client'
import ErrorNotice from '../../../components/ErrorNotice'
import SimpleSelect from '../../../components/SimpleSelect'
import { i18nT } from '../../../i18n/t'
import { KasLaunchForm, KasProjectDirInput } from './KasLaunchForm'
import { sidebarRuns } from './kasModel'
import { KasRunSections } from './KasRunSections'
import { useOpenRunInChat } from './KasRunView'
import { KasTaskRunnerRunCard } from './KasTaskRunnerRuns'
import { KasRecipeBadges, useProjectRunRows, useRememberedProject } from './KasWorkflowsPanel'
import { useKasChatRunTrees, useKasRecipes, useKasWorkflowsEnabled } from './useKasWorkflows'
import { useRecipePick, type RecipePickState } from './useRecipePick'

function errorText(error: unknown): string | null {
  if (!error) return null
  return error instanceof Error ? error.message : String(error)
}

/** What the Task Runner's Workflows tab and its run rail share. */
export interface KasTaskRunnerWorkflows {
  /** Kiro Agent owns workflows on this gateway: the tab exists. False while
   *  the engine probe is in flight, and then nothing is read. */
  enabled: boolean
  /** The Project field's text, which `commit` makes the picked project. */
  draft: string
  setDraft: (value: string) => void
  /** The picked project, remembered per device (`useRememberedProject`). */
  project: string
  commit: (value: string) => void
  /** The picked project's runs (`useProjectRunRows`). */
  runs: ReturnType<typeof useProjectRunRows>
  /** The picked recipe, held here so the pick outlives the tab's body, which
   *  unmounts while another tab shows. */
  recipePick: RecipePickState
  /** The run whose card is selected, if any. */
  selected: string | null
  select: (workflowId: string | null) => void
  /** The runs the page's run rail lists (`sidebarRuns`): each has its card on
   *  the tab before Show more, so a pick in the rail always has one to show. */
  railRuns: KasRunRow[]
  /** The card the tab scrolls into view once it is drawn, for a pick in the rail. */
  revealing: string | null
  /** Select `workflowId`'s card and have the tab scroll it into view. */
  reveal: (workflowId: string) => void
  /** The tab scrolled the card into view. */
  revealed: () => void
  /** The tab opens its whole list and scrolls to it once the list is read:
   *  the rail's All workflow runs. */
  listingAll: boolean
  /** Clear the selection and have the tab open its whole list, Completed past
   *  its Show more included, and scroll to it. */
  listAll: () => void
  /** The tab opened its whole list. */
  listedAll: () => void
}

/** The Workflows tab's state, for the page that draws the tab and its run rail. */
export function useKasTaskRunnerWorkflows(): KasTaskRunnerWorkflows {
  const { enabled } = useKasWorkflowsEnabled()
  const [draft, project, setDraft, commit] = useRememberedProject()
  const runs = useProjectRunRows(project, enabled)
  const recipePick = useState<string | null>(null)
  const [selected, select] = useState<string | null>(null)
  const railRuns = useMemo(() => sidebarRuns(runs.rows), [runs.rows])
  // The project's list reads no step tree, so a run the gateway has not watched
  // since it started has none: the rail's runs (also the tab's first cards) and
  // the selected card have theirs read through the chats that launched them.
  // The gateway reads a chat's newest runs, so an older run of a busy chat can
  // stay without a tree; its card still unfolds its meta line.
  const treeSlots = useMemo(() => {
    const picked = runs.rows.find(r => r.workflowId === selected)
    const want = picked ? [...railRuns, picked] : railRuns
    const slots = new Set(want.flatMap(r => (r.nodes.length === 0 && r.slotKey ? [r.slotKey] : [])))
    return [...slots].sort()
  }, [railRuns, runs.rows, selected])
  useKasChatRunTrees(treeSlots, enabled)
  const [revealing, setRevealing] = useState<string | null>(null)
  const reveal = useCallback((workflowId: string) => {
    select(workflowId)
    setRevealing(workflowId)
  }, [])
  const revealed = useCallback(() => setRevealing(null), [])
  const [listingAll, setListingAll] = useState(false)
  const listAll = useCallback(() => {
    select(null)
    setListingAll(true)
  }, [])
  const listedAll = useCallback(() => setListingAll(false), [])
  return {
    enabled,
    draft,
    setDraft,
    project,
    commit,
    runs,
    recipePick,
    selected,
    select,
    railRuns,
    revealing,
    reveal,
    revealed,
    listingAll,
    listAll,
    listedAll,
  }
}

/** The tab's body. Draw it only while `workflows.enabled`. */
export function KasTaskRunnerWorkflowsTab({ workflows }: { workflows: KasTaskRunnerWorkflows }) {
  const { draft, setDraft, project, commit, runs, selected, select, revealing, revealed } = workflows
  const { recipePick, listingAll, listedAll } = workflows
  const recipes = useKasRecipes(project, true)
  // Only launchable recipes (those KAS gave a `source`) can be picked and run
  // here; a sourceless recipe is viewable in Customize › Workflows but not
  // launchable, so it has no place in the launcher's picker.
  const list = useMemo(
    () => (recipes.data?.recipes ?? []).filter((r): r is typeof r & { source: string } => !!r.source),
    [recipes.data],
  )
  const { recipe, gone, pick, release, hold } = useRecipePick(list, { state: recipePick })
  // A recipe that left the list keeps its place in the picker with its form.
  const options = recipe && gone ? [recipe, ...list] : list
  const commitProject = (value: string) => {
    if (value !== project) release()
    commit(value)
  }
  const openRun = useOpenRunInChat()
  // All workflow runs in the rail: once the runs are read, the list opens in
  // full (`openAll` below) and its heading goes to the top of the view.
  const runsHeading = useRef<HTMLHeadingElement>(null)
  const listReady = !!project && !runs.loading
  useEffect(() => {
    if (!listingAll || !listReady) return
    runsHeading.current?.scrollIntoView?.({ block: 'start' })
    listedAll()
  }, [listingAll, listReady, listedAll])

  return (
    <section className="flex flex-col gap-3" data-testid="kas-task-runner-section">
      <p className="m-0 text-[13px] text-muted">
        <Workflow className="lucide-inline" /> {i18nT('apps.workflows.kas.panel_description')}
      </p>
      <KasProjectDirInput id="kas-task-runner-project" value={draft} onChange={setDraft} onCommit={commitProject} />
      {project ? (
        <div className="flex flex-wrap items-center gap-2">
          <label htmlFor="kas-task-runner-recipe" className="text-[13px] text-muted font-medium">
            {i18nT('apps.workflows.kas.recipe')}
          </label>
          <SimpleSelect
            id="kas-task-runner-recipe"
            aria-label={i18nT('apps.workflows.kas.recipe')}
            style={{ flex: '0 1 280px', minWidth: 200 }}
            options={options.map(r => r.source)}
            optionLabels={options.map(r => r.name)}
            value={recipe?.source ?? ''}
            onChange={pick}
            disabled={recipes.isLoading || options.length === 0}
            triggerFallback={
              recipes.isLoading
                ? i18nT('apps.workflows.kas.loading_recipes')
                : list.length === 0 && !recipes.error
                  ? i18nT('apps.workflows.kas.no_recipes')
                  : i18nT('apps.workflows.kas.choose_recipe')
            }
          />
          {recipe ? <KasRecipeBadges recipe={recipe} /> : null}
        </div>
      ) : (
        <p className="m-0 text-[12px] text-muted">{i18nT('apps.workflows.kas.pick_project')}</p>
      )}
      {/* No hand-off: the page keeps the other tabs' unsaved drafts (the
          workspace override, a refined spec), which a hand-off would unmount. */}
      <ErrorNotice title={i18nT('components.slashCommandMenu.workflows_load_failed')} message={errorText(recipes.error)} variant="inline" />
      {recipe ? (
        <>
          {recipe.description ? <p className="m-0 text-[13px] text-text">{recipe.description}</p> : null}
          {recipe.validationError ? (
            // No hand-off: the launch form below holds unsubmitted inputs.
            <ErrorNotice title={i18nT('apps.workflows.kas.invalid')} message={recipe.validationError} variant="inline" />
          ) : null}
          <KasLaunchForm key={recipe.source} recipe={recipe} project={project} idPrefix="kas-task-runner" gone={gone} hold={hold} />
        </>
      ) : null}
      {project ? (
        <>
          <h4 ref={runsHeading} className="m-0 mt-2 text-sm font-semibold text-text-strong scroll-mt-3">
            {i18nT('apps.workflows.kas.project_runs')}
          </h4>
          {/* No hand-off: the page keeps the other tabs' unsaved drafts, and a
              picked recipe's launch form above holds unsubmitted inputs. */}
          <ErrorNotice title={i18nT('apps.workflows.kas.runs_read_failed')} message={errorText(runs.error)} variant="inline" />
          {runs.rows.length > 0 ? (
            // Keyed by project, so another project's list starts folded. The
            // page's scroll has no bottom padding of its own.
            <KasRunSections
              key={project}
              runs={runs.rows}
              openAll={listingAll}
              pinnedBottomClass="bottom-0"
              listClassName="flex flex-col gap-1.5"
              renderRow={(row, mark) => (
                <KasTaskRunnerRunCard
                  row={row}
                  mark={mark}
                  selected={row.workflowId === selected}
                  onSelect={() => select(row.workflowId)}
                  reveal={row.workflowId === revealing}
                  onRevealed={revealed}
                  openRun={openRun(row)}
                />
              )}
            />
          ) : runs.loading ? (
            <p className="text-[12px] text-muted m-0" role="status">{i18nT('pages.hooksPage.loading')}</p>
          ) : runs.error ? null : (
            // A failed read says so above; "no runs" would be a claim it cannot make.
            <p className="m-0 text-[12px] text-muted border border-dashed border-border rounded p-4" data-testid="kas-runs-empty">
              {i18nT('apps.workflows.kas.no_runs')}
            </p>
          )}
        </>
      ) : null}
    </section>
  )
}
