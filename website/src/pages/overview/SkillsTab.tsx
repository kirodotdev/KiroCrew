import { useState, useMemo, useEffect, useId, useRef } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQuery, useMutation, useMutationState, useQueryClient } from '@tanstack/react-query'
import { Download, Loader2, RefreshCw, Sparkles } from 'lucide-react'
import { api, ApiError, type SkillScriptValidation } from '../../api/client'
import ProjectSkillsPlatformHint from '../../components/ProjectSkillsPlatformHint'
import ProjectSkillsTrustList from '../../components/ProjectSkillsTrustList'
import AskAgentButton from '../../components/AskAgentButton'
import { Badge, Card, Btn, Checkbox, SearchInput, EmptyState, Toggle } from '../../components/ui'
import InfoTip from '../../components/InfoTip'
import HoverTip from '../../components/HoverTip'
import Modal from '../../components/Modal'
import SkillForm, { assembleSkillContent, parseSkillContent, skillPathProblem, skillPostPath, type SkillFormData } from '../../components/SkillForm'
import SkillDirectoryBrowser from '../../components/SkillDirectoryBrowser'
import SkillBrowserModal from '../../components/SkillBrowserModal'
import DiffBlock from '../../components/DiffBlock'
import ErrorBoundary from '../../components/ErrorBoundary'
import ErrorNotice from '../../components/ErrorNotice'
import ListDetailBack from '../../components/ListDetailBack'
import { useListDetailView } from '../../hooks/useListDetailView'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
import { MORE_BELOW_MASK } from '../../components/ModelEffortDropdown'
import { useProvider } from '../../providers'
import type { Skill } from '../../types'
import SkillContextBudget from './SkillContextBudget'
import { SKILL_SORTS, pendingCreatedAt, siblingUpdates, sortByCreated, sortSkills, type SkillSort } from './skillSort'
import { bestFilterMatch } from '../../utils/filterSelection'
import SimpleSelect from '../../components/SimpleSelect'
import { useConfirm } from '../../components/ConfirmDialog'
import { EMPTY_FORM, useSkillDraftGuard } from './useSkillDraftGuard'

import { Trans } from 'react-i18next'

import { fmtBytes, fmtCompact, fmtDateTime, fmtList, fmtNumber, fmtRelative } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { uiLocation } from '../../uiLocations/uiLocation'
import { parseErrorCode, findReport, type ErrorReport } from '../../utils/errorReport'
import { SettingRef } from '../../components/settingRef/SettingRef'
import { putRowBack, takeRow } from '../../lib/optimisticRemoval'
import SkillsAuditModal, { type SkillAuditCluster, type SkillAuditMember, type SkillAuditSelection } from './SkillsAuditModal'

/**
 * The list-detail shell's height.
 *
 * `svh` (the viewport with browser chrome SHOWING) rather than `vh`: `vh`
 * resolves against the large viewport, so on a phone the pane runs under the
 * address bar and its bottom edge — which while narrow holds the only visible
 * pane — is unreachable. `svh` also does not re-resolve as the URL bar
 * animates, unlike `dvh`. Identical to `vh` on a desktop, where there is no
 * dynamic chrome. The `vh` declaration stays as the fallback for browsers
 * without `svh`, matching the shell's own `supports-[height:100dvh]` pattern.
 */
const PANE_SHELL_CLASS = 'flex gap-3 -mx-2 md:mx-0 h-[calc(100vh-260px)] supports-[height:100svh]:h-[calc(100svh-260px)] min-h-[420px]'

const APPROVE_PENDING_KEY = ['skills-pending-approve'] as const

/** Humanize a kebab/snake-case skill name for display. */
const displayName = (s: Skill) => s.name.replace(/[-_]/g, ' ').replace(/\b\w/g, c => c.toUpperCase())

/** A list row's usage text, or null for a skill with no recorded use.
 *
 *  `id` lets the row name this text as its description: the row's
 *  `aria-label` replaces its content, so without it a screen reader never
 *  hears the count. `aria-describedby` splits on whitespace and a skill
 *  directory name may hold a space, so the id percent-encodes whitespace,
 *  and `%` with it so distinct keys keep distinct ids. */
function skillUsage(s: Skill): { id: string; text: string; title: string } | null {
  if (!s.deliveries) return null
  const uses = fmtNumber(s.deliveries)
  return {
    id: `skill-usage-${s.key.replace(/[\s%]/g, c => encodeURIComponent(c))}`,
    text: i18nT('pages.overview.skillsTab.usage_short', { uses, when: fmtRelative(s.last_used_at) }),
    title: i18nT('pages.overview.skillsTab.usage_title', { uses, when: fmtDateTime(s.last_used_at) }),
  }
}

/** A skill only carries injection cost when a trigger can fire it, so the
 *  control is meaningless for a pinned (`always: true`) skill — the matcher
 *  skips those entirely — and for sources the dashboard cannot write.
 *
 *  `owned === false` is the backend's own write predicate: a skill reached
 *  through `skills.extra_paths` still reports `source: 'kirocrew'`, but
 *  `set_inject_on_trigger` refuses to rewrite it. Gating on the reported
 *  writability, not on source alone, is what keeps the UI from offering a
 *  toggle that always fails. */
const canControlInjection = (s: Skill) =>
  s.source === 'kirocrew' && !s.always && s.owned !== false

/** Edit and Delete write into the Kiro Crew skills folder, so only a row
 *  from that folder gets them. A `kirocrew` row reached through
 *  `skills.extra_paths` reports `owned: false` and stays read-only, like
 *  every other source. */
const canEditSkill = (s: Skill) => s.source === 'kirocrew' && s.owned !== false

/** The skill-detail query's value: SKILL.md text and its sha256, the edit base. */
type SkillDetail = { content: string; hash: string }

/** Short, human label for a skill's provenance — drives the source badge. */
function sourceLabel(source: Skill['source']): string | null {
  switch (source) {
    case 'package': return i18nT('pages.overview.skillsTab.package')
    case 'kiro-user': return '~/.kiro/skills'
    // Skills Kiro cloud syncs for the organization and for the user (read-only).
    case 'kiro-org': return i18nT('pages.overview.skillsTab.organization')
    case 'kiro-cloud': return i18nT('pages.overview.skillsTab.your_account')
    case 'kiro-workspace': return i18nT('pages.overview.skillsTab.workspace')
    default: return null  // kirocrew — the default home, no badge needed
  }
}

export default function SkillsTab() {
  const { confirm, cancel, confirmDialog } = useConfirm()
  const provider = useProvider()
  const queryClient = useQueryClient()
  const [searchParams, setSearchParams] = useSearchParams()
  const [creating, setCreating] = useState(false)
  const [formData, setFormData] = useState<SkillFormData>(EMPTY_FORM)
  const [skillFilter, setSkillFilter] = useState('')
  const [skillSort, setSkillSort] = useState<SkillSort>('default')
  const [selectedKey, setSelectedKey] = useState<string | null>(null)
  const [detailEditing, setDetailEditing] = useState(false)
  const [editReadError, setEditReadError] = useState('')
  // Multi-provider skill browser drawer (Add Skill button).
  const [skillBrowserOpen, setSkillBrowserOpen] = useState(false)
  const [auditOpen, setAuditOpen] = useState(false)
  const [auditFocus, setAuditFocus] = useState<{ pendingSlug: string; target: string } | null>(null)
  const [createError, setCreateError] = useState('')
  // Update/delete failures get their own state rather than sharing one string:
  // the save failure belongs next to the detail editor where the save was
  // attempted, the delete failure belongs on the list surface where the
  // rolled-back row reappears — one shared slot would render in the wrong place.
  const [updateError, setUpdateError] = useState('')
  // The delete state carries the journal's structured report next to the
  // display message: the visible text is a translated frame, not the raw
  // `err.message` the journal is keyed on, so ErrorNotice's own message-match
  // lookup would come up empty and the Ask-agent hand-off would lose the
  // endpoint/status/code context. Recovered once at onError time and passed
  // through the `report` prop; both halves clear together.
  const [deleteError, setDeleteError] = useState<{ message: string; report?: ErrorReport } | null>(null)
  // The hash of the SKILL.md the open edit session was seeded from. Save sends
  // it as the base, so the server refuses when an agent rewrote the file in
  // the meantime instead of silently reverting that edit.
  const [editBase, setEditBase] = useState<string | null>(null)
  // The file as it is now, read fresh after a save was refused for that
  // reason; the editor shows it and lets the user pick which version to keep.
  const [diskConflict, setDiskConflict] = useState<SkillDetail | null>(null)
  // Edit re-reads SKILL.md before seeding the form; true while that read runs.
  const [seeding, setSeeding] = useState(false)
  // A refused save re-reads the file to show it; Save stays off meanwhile, so
  // the stale base cannot be sent again before the conflict is on screen.
  const [conflictReading, setConflictReading] = useState(false)
  // Bumped when a conflict's Discard reseeds the editor, to remount SkillForm.
  const [formGen, setFormGen] = useState(0)
  const { editDirty, createDirty, seedEdit, leaveDraft } = useSkillDraftGuard(formData, detailEditing, confirm)

  // Deep-linkable view param: ?view=budget swaps to the control plane.
  // Entering the budget view PUSHES a history entry so browser Back returns to
  // Skills; leaving via the in-app affordance replaces (pops back cleanly).
  const viewBudget = searchParams.get('view') === 'budget'
  useEffect(() => {
    if (viewBudget) cancel()
  }, [viewBudget, cancel])
  const showBudget = () => setSearchParams(prev => { const next = new URLSearchParams(prev); next.set('view', 'budget'); return next })
  const hideBudget = () => setSearchParams(prev => { const next = new URLSearchParams(prev); next.delete('view'); return next }, { replace: true })

  const { data: skills = [], isLoading, isFetching, refetch, error: listError } = useQuery<Skill[]>({
    queryKey: ['skills'],
    queryFn: () => api.skills(),
    // Fetch fresh on each mount so an approved/edited skill is reflected the
    // moment the tab opens (the 30s global staleTime otherwise serves a cached
    // list). The shared ['skills'] cache still backs the palette/picker.
    staleTime: 0,
    refetchOnMount: 'always',
  })

  // Edit and conflict recovery fetch the current text and hash on demand.
  // The directory browser fetches its own copy for display.
  const fetchSkillDetail = (key: string): Promise<SkillDetail> =>
    api.skill(key).then(d => ({ content: d.content || '', hash: d.hash }))
  // The live selection, for beginEdit's await: a row clicked while the read
  // runs must not open an editor on the skill the user just left.
  const selectedKeyRef = useRef(selectedKey)
  useEffect(() => { selectedKeyRef.current = selectedKey }, [selectedKey])
  // Gives mutation callbacks a fresh view of detailEditing without capturing
  // a stale closure value: the deleteSkill onSuccess fires after an await,
  // by which point the user may have entered edit mode since the mutation
  // started, so reading detailEditing directly from the closure yields the
  // value at call time, not the current value. Written during render (not in
  // an effect) so the ref is current before any passive effects flush — a
  // useEffect sync would share the same post-commit batch as useMutation's
  // observer.setOptions and lose the same race this ref is meant to close.
  const detailEditingRef = useRef(detailEditing)
  detailEditingRef.current = detailEditing

  const createSkill = useMutation({
    mutationFn: ({ name, content }: { name: string; content: string }) => api.createSkill(name, content),
    onSuccess: () => {
      setFormData(EMPTY_FORM)
      setCreating(false)
      setCreateError('')
      queryClient.invalidateQueries({ queryKey: ['skills'] })
      // A new live skill can change any pending row's related-skill hints.
      queryClient.invalidateQueries({ queryKey: ['skills-audit'] })
    },
    // The form's sanitizeSkillName mirror gates most bad names before they leave
    // the browser, but it is a mirror rather than the authority: a name the
    // preview accepted and the server did not still lands here. `invalid_name`
    // is the empty-sanitize refusal a non-Latin name earns, and it is the one
    // whose English prose the user seeing it is least able to read, so it gets a
    // translated hint; every other code's server prose is already actionable.
    onError: (e: Error) => {
      const code = e instanceof ApiError ? parseErrorCode(e.body) : undefined
      setCreateError(code === 'invalid_name'
        ? i18nT('components.skillForm.invalid_name_hint')
        : e.message)
    },
  })

  const updateSkill = useMutation({
    mutationFn: ({ key, content, base }: { key: string; content: string; base: string }) => api.updateSkill(key, content, base),
    onSuccess: () => {
      setDetailEditing(false)
      setUpdateError('')
      setDiskConflict(null)
      // Deliberately NO setDeleteError(null) here: a delete failure that
      // arrived while this editor was open was suppressed the whole time, and
      // clearing it now would drop it unseen — the rolled-back row would sit
      // in the list with no explanation, the original silent-failure symptom.
      // A banner the user had already seen was retired when they entered the
      // editor (the Edit button clears it), so nothing stale survives to
      // contradict this success.
      queryClient.invalidateQueries({ queryKey: ['skills'] })
      queryClient.invalidateQueries({ queryKey: ['skill-detail'] })
      queryClient.invalidateQueries({ queryKey: ['skills-audit'] })
    },
    // Same narrow as createSkill above. `readonly_skill_prefix` is the one
    // coded refusal the PUT verb returns, and its server prose names on-disk
    // territories — filesystem trivia next to a Save button — so it gets the
    // translated hint. Every other failure keeps the server's own message;
    // the notice's translated "Save failed" title carries the frame, so the
    // message stays the raw actionable half (and the journal's lookup key).
    onError: (e: Error, { key }) => {
      const code = e instanceof ApiError ? parseErrorCode(e.body) : undefined
      // The file was edited after the form was seeded. Nothing was written;
      // keep the draft, read the file as it is now and show both. A failed
      // read leaves nothing to compare against, so it is reported as the
      // ordinary save failure.
      if (code === 'content_conflict') {
        setUpdateError('')
        setConflictReading(true)
        queryClient.fetchQuery({ queryKey: ['skill-detail', key], queryFn: () => fetchSkillDetail(key), staleTime: 0 })
          .then(
            current => { if (selectedKeyRef.current === key) setDiskConflict(current) },
            () => setUpdateError(e.message),
          )
          .finally(() => setConflictReading(false))
        return
      }
      setUpdateError(code === 'readonly_skill_prefix'
        ? i18nT('pages.overview.skillsTab.readonly_skill_error')
        : e.message)
    },
  })

  /** Open the editor only after a fresh read of SKILL.md succeeds. A failed
   *  read keeps the detail pane open and reports the error beside Edit.
   *  Create New Skill is off while the read runs: both forms share formData,
   *  so a late seed would overwrite a new-skill draft. */
  const beginEdit = async (key: string) => {
    if (seeding) return
    setEditReadError(''); setUpdateError(''); setDeleteError(null)
    setSeeding(true)
    let detail: SkillDetail
    try {
      detail = await queryClient.fetchQuery({ queryKey: ['skill-detail', key], queryFn: () => fetchSkillDetail(key), staleTime: 0 })
    } catch (error) {
      if (selectedKeyRef.current === key) setEditReadError(error instanceof Error ? error.message : String(error))
      return
    } finally {
      setSeeding(false)
    }
    if (selectedKeyRef.current !== key) return
    setEditReadError('')
    setDiskConflict(null)
    setEditBase(detail.hash)
    setFormData(seedEdit(parseSkillContent(detail.content, key)))
    setDetailEditing(true)
  }

  /** Resolve a conflict. `discard` reseeds the form from the current file and
   *  drops the draft; otherwise the draft replaces the current file, which the
   *  notice showed. Either way the current file's hash is the next base. */
  const resolveConflict = (key: string, discard: boolean) => {
    if (diskConflict === null) return
    const current = diskConflict
    setDiskConflict(null)
    setEditBase(current.hash)
    if (discard) {
      setFormData(seedEdit(parseSkillContent(current.content, key)))
      // Remount the form: its raw/structured mode is initialized from the
      // data it mounts with, so a raw-mode editor would otherwise keep
      // showing an empty raw textarea over the reseeded structured fields.
      setFormGen(g => g + 1)
    } else updateSkill.mutate({ key, content: assembleSkillContent(formData), base: current.hash })
  }

  const deleteSkill = useMutation({
    mutationFn: (key: string) => api.deleteSkill(key),
    onMutate: async (key) => {
      // A retry retires the previous failure banner immediately: leaving the
      // old "could not delete" up while the new attempt is in flight would
      // report a stale outcome as current. A fresh failure re-sets it.
      setDeleteError(null)
      await queryClient.cancelQueries({ queryKey: ['skills'] })
      const removed = takeRow(queryClient.getQueryData<Skill[]>(['skills']), s => s.key === key)
      queryClient.setQueryData<Skill[]>(['skills'], old => old?.filter(s => s.key !== key) ?? [])
      return { removed }
    },
    onSuccess: (_data, key) => {
      // A row picked while the delete was in flight is the user's choice now,
      // so only the deleted skill's own selection is torn down.
      // An OPEN editor must survive this teardown, whatever its save state:
      // dropping the selection or the editing flag unmounts it (a null
      // selection alone does, via the placeholder branch), which discards a
      // typed-but-unsaved draft outright and leaves an in-flight PUT's later
      // rejection with nothing to render it. `!detailEditingRef.current` covers
      // both — a pending save can only exist while the editor is open, since
      // every path that leaves it is disabled or no-ops during the save window.
      // Outside the editor, the original teardown applies. The ref is used
      // rather than the state variable to avoid a stale closure: onSuccess
      // executes after an async await, and the user may have entered edit mode
      // after the mutation was called but before it resolved.
      if (!detailEditingRef.current && selectedKeyRef.current === key) {
        setSelectedKey(null)
        setDetailEditing(false)
      }
      setDeleteError(null)
      // Discover results carry an installed flag derived from the skills
      // dir -- drop them so the Add Skill browser reflects the deletion.
      queryClient.invalidateQueries({ queryKey: ['discover-skills'] })
      // A deleted live skill must not stay linked from a pending row.
      queryClient.invalidateQueries({ queryKey: ['skills-audit'] })
    },
    onError: (err: Error, key, context) => {
      // Only this skill's row comes back: a whole-list snapshot would also
      // revive a skill another delete removed while this one was in flight.
      queryClient.setQueryData<Skill[]>(['skills'], old => putRowBack(old, context?.removed, s => s.key === key))
      // Rollback first (above), then say why the row came back:
      // reversing the optimistic write alone re-renders the deleted row with
      // no explanation, which reads as the delete silently not working.
      // The report is looked up by the ORIGINAL message before it is framed.
      // The banner names the skill the way the ROW does (its display name,
      // from the row this delete removed), so the reader matches banner to
      // row without decoding the raw key.
      const target = context?.removed?.row
      const code = err instanceof ApiError ? parseErrorCode(err.body) : undefined
      // The frame ALWAYS carries the skill name and the word "delete" — a bare
      // hint next to several rows would name neither what failed nor on which
      // skill. A coded refusal swaps only the {{error}} half for its hint.
      setDeleteError({
        report: findReport(err.message),
        message: i18nT('pages.overview.skillsTab.delete_failed_error', {
          name: target ? displayName(target) : key,
          error: code === 'readonly_skill_prefix'
            ? i18nT('pages.overview.skillsTab.readonly_skill_error')
            : err.message,
        }),
      })
    },
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ['skills'] })
    },
  })

  // Two groups: skills KiroCrew can edit (kirocrew + kiro-cli's own dirs) and
  // read-only AIM-package skills.  The text filter is applied to both.
  const { localSkills, packageSkills } = useMemo(() => {
    const q = skillFilter.toLowerCase()
    const match = (s: Skill) => !q || (s.name + ' ' + s.key + ' ' + (s.description || '')).toLowerCase().includes(q)
    return {
      localSkills: sortSkills(skills.filter(s => s.source !== 'package').filter(match), skillSort),
      packageSkills: sortSkills(skills.filter(s => s.source === 'package').filter(match), skillSort),
    }
  }, [skills, skillFilter, skillSort])

  const allFiltered = useMemo(() => [...localSkills, ...packageSkills], [localSkills, packageSkills])
  const selectedSkill = useMemo(() => skills.find(s => s.key === selectedKey) ?? null, [skills, selectedKey])

  // Narrow viewport shows one pane at a time; a desktop shows both.
  const { isMobile, showList, showDetail, openDetail, closeDetail } = useListDetailView()

  // A long list is cut at the pane's height, and with the scrollbar hidden
  // until scroll a mouse user saw a list that just ended. The bottom fade says
  // more rows sit below (see MORE_BELOW_MASK). A filter or sort changes the
  // rows, not the scroller's own box, so no observer on the scroller sees it.
  const [attachList, listEdges, remeasureList] = useScrollEdgesY<HTMLDivElement>()
  useEffect(() => { remeasureList() }, [allFiltered, remeasureList])

  // Keep a valid selection: default to the first skill, and recover if the
  // current selection is filtered out or deleted.  Suspended while editing:
  // selectedSkill is derived from the *unfiltered* skills array, so the
  // editor stays mounted even if the skill is filtered out of the list —
  // auto-reselecting here would silently discard unsaved form changes.
  // A row the user clicked stays open while the filter still shows it. A row
  // this effect opened by itself is only a default, so a new filter moves it
  // to the best match for what was typed.
  const userPickedRef = useRef(false)
  useEffect(() => {
    if (detailEditing) return
    if (allFiltered.length === 0) { if (selectedKey !== null) setSelectedKey(null); return }
    const visible = !!selectedKey && allFiltered.some(s => s.key === selectedKey)
    if (visible && (userPickedRef.current || !skillFilter.trim())) return
    const best = bestFilterMatch(allFiltered, skillFilter, s => [s.name, s.key, displayName(s)])
    if (best && best.key !== selectedKey) {
      userPickedRef.current = false
      setSelectedKey(best.key)
    }
  }, [allFiltered, selectedKey, detailEditing, skillFilter])

  // Moving on to another skill also retires a delete failure — but only one
  // the user could have SEEN: the test is the banner's own render gate
  // (visible unless the editor is showing), so a click made from inside a
  // visible editor keeps the suppressed failure for later display, while a
  // click made with the banner on screen — the mobile latched-session list
  // included — retires it as acknowledged. While a save is in
  // flight the click is a no-op instead — switching rows would unmount the
  // editor mid-request, and the PUT's outcome (a failure included) would
  // report nowhere; the Cancel button is disabled for the same window.
  const selectSkill = (s: Skill) => {
    if (updateSkill.isPending) return
    // A LATCHED edit session (mobile Back) holds the only copy of a draft,
    // and on a phone a row tap is the only way back to the detail pane —
    // changing selection here would end the session and the next Edit would
    // reseed formData, silently discarding the draft. Reopen the latched
    // editor instead; leaving it goes through its own explicit exits (Cancel,
    // Save), which settle the draft's fate visibly. Only while the latched
    // selection still resolves: if the skill vanished underneath the latch
    // (an external delete picked up by a refetch), reopening would land on
    // the no-selection placeholder — the one detail branch with no Back —
    // so a dead latch falls through to the normal select path instead.
    if (detailEditing && !showDetail && selectedSkill) { openDetail(); return }
    leaveDraft(editDirty, () => {
      if (!(detailEditing && showDetail)) setDeleteError(null)
      setEditReadError(''); userPickedRef.current = true
      setSelectedKey(s.key); setDetailEditing(false); openDetail()
    })
  }

  const focusAuditMember = (member: SkillAuditMember): SkillAuditSelection => {
    // An open edit session holds the only copy of its draft, and selecting a
    // live member would end it. Keep the modal open and say so, rather than
    // closing it onto an editor for a different skill than the link named;
    // leaving the draft goes through Cancel or Save, which settle it.
    if (detailEditing && member.kind !== 'pending') return 'draft_open'
    let rowId: string
    if (member.kind === 'pending' && member.slug) {
      rowId = `pending-skill-row-${member.slug}`
      // A pending candidate can be approved or dismissed while the modal is
      // open; confirm its row is still rendered before closing.
      if (!document.getElementById(rowId)) return 'missing'
    } else {
      // A live member's name is its catalog key. A frontmatter display name is
      // not an identifier: another skill can carry this key as its display name.
      // Membership is read from the unfiltered data, not the DOM, because on a
      // phone the list pane is unmounted while a skill's detail is open, and a
      // search typed in the list hides rows that are still live. A hidden row
      // is revealed by clearing the search: the keep-a-valid-selection effect
      // would otherwise move the selection off a row the filter excludes.
      // The audit names a skill by its loader name; the catalog can list it under
      // a qualified key (`kiro-user/deploy`) that carries the name as an alias.
      // The exact key wins, and the row is addressed by the canonical key.
      const skill =
        skills.find(item => item.key === member.name) ??
        skills.find(item => item.aliases?.includes(member.name))
      if (!skill) return 'missing'
      rowId = `skill-row-${skill.key}`
      if (!allFiltered.some(item => item.key === skill.key)) setSkillFilter('')
      selectSkill(skill)
    }
    setAuditOpen(false)
    requestAnimationFrame(() => {
      const row = document.getElementById(rowId)
      row?.scrollIntoView?.({ block: 'center', behavior: 'smooth' })
      row?.focus()
    })
    return 'selected'
  }

  /** One row in the left list. */
  const renderRow = (s: Skill) => {
    const isSel = s.key === selectedKey
    // While a save is in flight `selectSkill` no-ops; the row says so instead
    // of keeping its live cursor and hover — a silent no-op on a control that
    // looks live reads as a broken UI.
    const rowInert = updateSkill.isPending
    const usage = skillUsage(s)
    return (
      <div
        id={`skill-row-${s.key}`}
        key={s.key}
        role="button"
        tabIndex={0}
        aria-current={isSel ? 'true' : undefined}
        aria-disabled={rowInert ? 'true' : undefined}
        aria-label={i18nT('pages.overview.skillsTab.select', { name: displayName(s) })}
        aria-describedby={usage?.id}
        onClick={() => selectSkill(s)}
        onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); selectSkill(s) } }}
        className={`flex flex-col gap-0.5 px-3 py-2.5 rounded-md mb-1 transition-colors ${
          rowInert ? 'cursor-default opacity-60' : 'cursor-pointer'
        } ${
          isSel ? 'list-selected bg-accent-subtle' : `bg-bg-elevated ${rowInert ? '' : 'hover:bg-bg-hover'}`
        }`}
      >
        <div className="flex items-center gap-1.5 min-w-0">
          <span className="text-[13px] font-semibold text-text truncate flex-1">{displayName(s)}</span>
          {s.source === 'package'
            ? <span className="text-[10px] px-1.5 py-[1px] rounded-full bg-aim-subtle text-aim border border-aim/30 font-bold shrink-0">{i18nT('pages.overview.skillsTab.package')}</span>
            : s.always
              ? <span className="text-[10px] px-1.5 py-[1px] rounded-full bg-ok-subtle text-ok-text font-bold shrink-0">{i18nT('pages.overview.skillsTab.auto')}</span>
              : s.inject_on_trigger === false
                ? <span className="text-[10px] px-1.5 py-[1px] rounded-full bg-accent-subtle text-accent border border-accent/30 font-bold shrink-0">{i18nT('pages.overview.skillsTab.pointer')}</span>
                : <span className="text-[10px] px-1.5 py-[1px] rounded-full bg-bg-elevated text-muted border border-border font-bold shrink-0">{i18nT('pages.overview.skillsTab.on_demand')}</span>}
        </div>
        <div className="flex items-baseline gap-2 min-w-0">
          {/* The usage text narrows this line, so the key carries its own title
           *  for the part the ellipsis hides. */}
          <span className="text-[11px] text-muted font-mono truncate flex-1" title={s.key}>{s.key}</span>
          {usage && <span id={usage.id} className="text-[11px] text-muted whitespace-nowrap shrink-0" title={usage.title}>{usage.text}</span>}
        </div>
        {s.loaded_by_agents && s.loaded_by_agents.length > 0 && (
          <div className="text-[10px] text-muted/70 truncate" title={i18nT('pages.overview.skillsTab.loaded_by_2', { agents: fmtList(s.loaded_by_agents, { style: 'narrow' }) })}>
            {i18nT('pages.overview.skillsTab.loaded_by_agents', { count: s.loaded_by_agents.length })}
          </div>
        )}
      </div>
    )
  }

  if (isLoading) return (<>
    {confirmDialog}
    <h4 className="text-sm font-semibold text-text-strong mb-2 flex items-center gap-2">{i18nT('pages.overview.skillsTab.skills')} <InfoTip text={i18nT('pages.overview.skillsTab.on_demand_skills_loaded_when_the_agent_determine')} /> <Btn primary disabled>{i18nT('pages.overview.skillsTab.create_new_skill')}</Btn></h4>
    <Card>
      <div className="flex items-center gap-2 mb-3"><div className="h-8 max-w-[480px] flex-1 rounded-md animate-pulse" style={{ background: 'var(--border)', opacity: 0.5 }} /></div>
      <div className={PANE_SHELL_CLASS}>
        <div className="w-[240px] shrink-0 space-y-1">{Array.from({ length: 6 }).map((_, i) => (
          <div key={i} className="h-[58px] rounded-md animate-pulse" style={{ background: 'var(--border)', opacity: 0.5, animationDelay: `${i * 80}ms` }} />
        ))}</div>
        <div className="flex-1 rounded-md animate-pulse" style={{ background: 'var(--border)', opacity: 0.3 }} />
      </div>
    </Card>
  </>)

  // Control plane: full-page budget view, deep-linkable via ?view=budget.
  if (viewBudget) return <>{confirmDialog}<SkillContextBudget onBack={hideBudget} /></>

  // One predicate for the Create button's `disabled` and its onClick guard, so
  // the two can never disagree — a keyboard activation that races the disabled
  // attribute would otherwise send a request the button was already refusing.
  // `.trim()` is what makes a whitespace-only name a non-submission rather than a
  // truthy string that earns an untranslated `name is required` 400.
  const createCanSubmit = formData.name.trim() !== ''
    && skillPathProblem(formData.name, formData.category) === null
    && !createSkill.isPending

  return (<>
    {confirmDialog}
    <PendingSkillsPanel
      sort={skillSort}
      askAgent={!detailEditing}
      onOpenAudit={(pendingSlug, target) => {
        setAuditFocus({ pendingSlug, target })
        setAuditOpen(true)
      }}
    />
    <ProjectSkillsPlatformHint />
    <ProjectSkillsTrustList />
    {auditOpen && (
      // The modal ships in this tab's chunk. This boundary keeps a render crash
      // inside the tab instead of the app-shell error screen. While a draft is
      // open, only Retry is offered: the Ask-agent hand-off is a hard navigation
      // that would unmount the tab and lose the draft.
      <ErrorBoundary retryOnly={detailEditing}>
        <SkillsAuditModal
          open
          onClose={() => setAuditOpen(false)}
          onSelectMember={focusAuditMember}
          focus={auditFocus}
          askAgent={!detailEditing}
        />
      </ErrorBoundary>
    )}
    {/* Create Skill Modal */}
    {/* The gate reads the SANITIZED name and category, not the raw ones and not
        the combined path: a segment that sanitizes to nothing (typically one
        written entirely in a non-Latin script) would otherwise pass
        `!formData.name`, or hide behind a surviving sibling segment, and reach the
        server only to be silently renamed or refused with an English 400. A name
        that is nothing BUT separators (`/`) is the sharpest case, because the
        surviving sibling is the category and the skill lands under it with the
        name discarded — hence skillPathProblem, not a bare emptiness test.
        `isPending` closes the same window a second time over, since an in-flight
        create must not be re-sent or abandoned mid-request. */}
    <Modal open={creating} guardAccidentalDismiss={createDirty} onClose={() => { if (!createSkill.isPending) leaveDraft(createDirty, () => setCreating(false)) }} title={i18nT('pages.overview.skillsTab.create_new_skill')} maxWidth={560} footer={<>
      <Btn disabled={createSkill.isPending} onClick={() => leaveDraft(createDirty, () => setCreating(false))}>{i18nT('pages.overview.skillsTab.cancel')}</Btn>
      <Btn primary onClick={() => { if (!createCanSubmit) return; createSkill.mutate({ name: skillPostPath(formData.name, formData.category), content: assembleSkillContent(formData) }) }} disabled={!createCanSubmit}>{i18nT('pages.overview.skillsTab.create')}</Btn>
    </>}>
      <SkillForm data={formData} onChange={setFormData} />
      {createError && <p className="text-danger text-[12px] mt-2">{createError}</p>}
    </Modal>

    {/* No top margin: the pane that hosts this tab owns the gap under the tab
      * strip (SidePanelLayout's narrow `pt-3`, the desktop header's `pb-3`).
      * A margin here would stack on top of it and put this tab further from the
      * divider than the tabs whose first element is a Card. Dropped outright
      * rather than with `first:mt-0`, because `PendingSkillsPanel` above returns
      * null when nothing is pending — this heading moves in and out of
      * `:first-child` with the pending count, so a positional rule would make
      * the gap depend on it. */}
    <h4 className="text-sm font-semibold text-text-strong mb-2 flex flex-wrap items-center gap-2">{i18nT('pages.overview.skillsTab.skills_count', { count: skills.length })} <InfoTip text={i18nT('pages.overview.skillsTab.skills_tip')} /> <span className="w-full md:w-auto md:ml-auto flex flex-col md:flex-row items-stretch md:items-center [&>button]:justify-center md:[&>button]:justify-start gap-2"><Btn onClick={showBudget} className="text-accent border-accent/30 bg-accent/5 hover:bg-accent/10">{i18nT('pages.overview.skillsTab.budget_doorway_static')}</Btn><Btn onClick={() => setSkillBrowserOpen(true)} {...uiLocation('skills.add')}><Download size={14} /> {i18nT('pages.overview.skillsTab.add_skill')}</Btn><Btn primary disabled={seeding || updateSkill.isPending} onClick={() => { if (seeding || updateSkill.isPending) return; leaveDraft(editDirty, () => { setDetailEditing(false); setFormData(EMPTY_FORM); setCreateError(''); setCreating(true) }) }} {...uiLocation('skills.create')}>{i18nT('pages.overview.skillsTab.create_new_skill')}</Btn></span></h4>
    <p className="text-[12px] text-muted mb-2"><Trans i18nKey="pages.overview.skillsTab.auto_create_hint" components={{ settingRef: <SettingRef configKey="skills.auto_create_from_sessions" /> }} /></p>
    <Card>
      {/* Wraps instead of squeezing the search: beside the sort and refresh
        * controls, a 320px pane leaves the field about 80px wide. */}
      <div className="flex flex-wrap items-center gap-2 mb-3">
        <div className="relative max-w-[480px] flex-1 min-w-48">
          <SearchInput placeholder={i18nT('pages.overview.skillsTab.filter_skills')} value={skillFilter} onChange={e => setSkillFilter(e.target.value)} />
          {skillFilter && <button className="absolute right-2 top-1/2 -translate-y-1/2 text-muted hover:text-text transition-colors cursor-pointer" onClick={() => setSkillFilter('')} aria-label={i18nT('pages.overview.skillsTab.clear_search')}>{"\u00d7"}</button>}
        </div>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <SimpleSelect
            className="w-auto h-8"
            // The trigger hugs its value, so the list must not inherit that
            // width: at it, "Default order" wraps onto two lines.
            contentClassName="min-w-max"
            aria-label={i18nT('pages.overview.skillsTab.sort_label')}
            options={SKILL_SORTS}
            optionLabels={[
              i18nT('pages.overview.skillsTab.sort_default'),
              i18nT('pages.overview.skillsTab.sort_most_used'),
              i18nT('pages.overview.skillsTab.sort_recently_used'),
              i18nT('pages.overview.skillsTab.sort_newest_first'),
            ]}
            value={skillSort}
            onChange={v => setSkillSort(v as SkillSort)}
          />
          <Btn onClick={() => { setAuditFocus(null); setAuditOpen(true) }}>
            {i18nT('pages.overview.skillsTab.audit_find_overlapping_skills')}
          </Btn>
          {/* Inert while a refresh runs, so the name carries the reason: an inert
              "Refresh skills" reads as unavailable, not busy. `aria-disabled` plus
              the guard, NOT `disabled`: `disabled` leaves the tab order and drops a
              keyboard user's focus to the page for the whole refresh. */}
          <Btn onClick={() => { if (!isFetching) void refetch() }} aria-disabled={isFetching || undefined} className="aria-disabled:opacity-30 aria-disabled:cursor-default" aria-label={isFetching ? i18nT('pages.overview.skillsTab.refreshing_skills') : i18nT('pages.overview.skillsTab.refresh_skills')} {...uiLocation('skills.refresh')}><RefreshCw size={14} className={isFetching ? 'animate-spin' : ''} /></Btn>
        </div>
      </div>

      {/* The delete failure lands here on the LIST surface, not in the detail
        * pane: the mutation's rollback re-renders the deleted row, so the
        * notice must sit next to the row that came back — the detail pane may
        * have moved on (mobile shows one pane at a time). The hand-off is only
        * safe because this banner never co-renders with a VISIBLE editor: the
        * render is gated on the editor actually showing (detailEditing AND
        * showDetail), which also covers a delayed failure arriving after the
        * user already opened another skill's editor. On a phone, Back latches
        * detailEditing (that latch restores the draft across a breakpoint
        * crossing) while showDetail goes false — the banner may then show on
        * the list. The error is retained, so it displays once the editor is
        * out of view; dismiss, row selection, and a later success retire it. */}
      {!(detailEditing && showDetail) && (
        /* No hand-off while an edit session is LATCHED (mobile Back hides the
           editor without ending it): the hand-off navigates to the chat and
           unmounts this tab, and the latched formData is still the only copy
           of that draft. The hand-off returns as soon as no session holds a
           draft. */
        <ErrorNotice className="mb-3" askAgent={!detailEditing} message={deleteError?.message} report={deleteError?.report} onDismiss={() => setDeleteError(null)} testId="skill-delete-failure" />
      )}
      {/* A failed list read, first load or Refresh. The list below is the last good
          read, so without this a failed refresh looks like one with no changes.
          No hand-off: an open edit session may still hold the only copy of a draft. */}
      {listError && (
        <ErrorNotice className="mb-3" message={listError.message} testId="skill-list-failure" />
      )}
      {/* A save failure whose editor is NOT mounted: a viewport crossing
        * (desktop -> phone) can hide the detail pane while the edit session
        * stays latched, so a PUT that rejects afterwards has no editor to
        * report in. Show the retained failure here instead. Same retire rules
        * as the in-editor notice (dismiss, Edit re-entry, a later success);
        * a row tap reopens the latched editor, which then shows it inline.
        * No hand-off: the latched draft is still the only copy of the edit. */}
      {detailEditing && !showDetail && updateError && (
        <ErrorNotice className="mb-3" variant="inline" title={i18nT('pages.overview.skillsTab.update_failed_title')} message={updateError} onDismiss={() => setUpdateError('')} testId="skill-update-failure-list" />
      )}
      {/* Same latched case for a disk conflict: its choices live in the
        * editor, which a row tap reopens, so the list only names it.
        * No hand-off: the latched formData is still the only copy of the draft. */}
      {detailEditing && !showDetail && diskConflict !== null && (
        <ErrorNotice className="mb-3" variant="inline" messagePlacement="below" title={i18nT('pages.overview.skillsTab.disk_conflict_title')} message={i18nT('pages.overview.skillsTab.disk_conflict_list_message', { name: selectedSkill ? displayName(selectedSkill) : '' })} testId="skill-disk-conflict-list" />
      )}

      {skills.length === 0 ? <EmptyState icon={<Sparkles className="lucide-inline" />} title={i18nT('pages.overview.skillsTab.no_skills_yet')} subtitle={i18nT('pages.overview.skillsTab.empty_subtitle')} action={<Btn onClick={() => setSkillBrowserOpen(true)}><Download size={14} /> {i18nT('pages.overview.skillsTab.add_skill')}</Btn>} /> : (
        /* List-detail: skill list (pane 1) on the left, then the directory
         *  browser (panes 2+3: file tree + file content) on the right. */
        <div className={PANE_SHELL_CLASS}>
          {/* Pane 1 — skill list. */}
          {/* The rows scroll in an inner box: a mask clips everything outside
              the masked element, so on the pane it would also fade the border. */}
          {showList && <div className={`${isMobile ? 'w-full' : 'w-[240px]'} shrink-0 flex flex-col border border-border rounded-md`}>
            <div ref={attachList} className={`flex-1 min-h-0 overflow-y-auto p-2 ${listEdges.bottom ? MORE_BELOW_MASK : ''}`} role="listbox" aria-label={i18nT('pages.overview.skillsTab.skills')}>
              {localSkills.map(renderRow)}
              {packageSkills.length > 0 && (
                <div className="mt-2">
                  <div className="text-[11px] text-aim font-semibold tracking-wider px-2 py-1.5 mb-1" title={i18nT('pages.overview.skillsTab.skills_from_read_only', { name: provider.labels.pluginRegistryName })}>
                    {provider.labels.pluginRegistryName.toUpperCase()}
                  </div>
                  {packageSkills.map(renderRow)}
                </div>
              )}
              {allFiltered.length === 0 && <div className="text-muted/70 text-[12px] italic px-2 py-2">{i18nT('pages.overview.skillsTab.no_skills_match_query', { query: skillFilter })}</div>}
            </div>
          </div>}

          {/* Panes 2+3 — directory browser, or the edit form */}
          {showDetail && <div className="flex-1 min-w-0 flex flex-col border border-border rounded-md bg-card overflow-hidden">
            {!selectedSkill ? (
              <div className="flex items-center justify-center h-full text-muted text-[13px]">{i18nT('pages.overview.skillsTab.select_a_skill_to_view_its_files')}</div>
            ) : detailEditing ? (
              <div className="flex flex-col h-full min-h-0">
                {/* Back gets its own full-width row rather than joining the
                    action row: with Cancel and Save already there, adding a
                    third control to one row trips AUTOSDE's
                    max-two-buttons-per-row. A row that already carries three is
                    tolerated; a compliant one may not grow into that. */}
                {/* Same in-flight window as Cancel and row selection: on a
                    phone this is the editor's only other exit, and taking it
                    mid-save would unmount the pane that renders the save's
                    failure. Back deliberately does NOT exit the edit session:
                    the latched detailEditing is what restores the draft if
                    the viewport crosses back over the desktop breakpoint.
                    The delete banner handles the latched state itself — its
                    gate only suppresses it while the editor is VISIBLE. */}
                {isMobile && (
                  <div className="px-4 pt-2.5 shrink-0">
                    <ListDetailBack label={i18nT('pages.overview.skillsTab.skills')} disabled={updateSkill.isPending} onBack={() => { if (updateSkill.isPending) return; closeDetail() }} />
                  </div>
                )}
                <div className="flex items-center justify-between gap-2 flex-wrap px-4 py-2.5 border-b border-border shrink-0">
                  <span className="text-sm font-mono font-bold text-text-strong truncate">{selectedSkill.key}</span>
                  <div className="flex gap-2 shrink-0">
                    <Btn disabled={updateSkill.isPending} onClick={() => leaveDraft(editDirty, () => setDetailEditing(false))}>{i18nT('pages.overview.skillsTab.cancel')}</Btn>
                    <Btn primary disabled={updateSkill.isPending || diskConflict !== null || conflictReading} onClick={() => { if (editBase === null) return; updateSkill.mutate({ key: selectedSkill.key, content: assembleSkillContent(formData), base: editBase }) }}>{updateSkill.isPending ? <><Loader2 size={14} className="animate-spin" /> {i18nT('pages.overview.skillsTab.saving')}</> : i18nT('pages.overview.skillsTab.save')}</Btn>
                  </div>
                </div>
                {updateError && (
                  <div className="px-4 pt-2.5 shrink-0">
                    {/* No hand-off: it navigates to the chat, which unmounts
                        this editor — and a failed save means the form below
                        holds the ONLY copy of the edit. This is exactly the
                        draft-loss case ErrorNotice's opt-in exists for. The
                        title carries the translated frame so the message can
                        stay the raw server text (the journal's lookup key);
                        dismiss matches the delete banner, so the two notices
                        read as the same species. */}
                    <ErrorNotice variant="inline" title={i18nT('pages.overview.skillsTab.update_failed_title')} message={updateError} onDismiss={() => setUpdateError('')} testId="skill-update-failure" />
                  </div>
                )}
                <div className="flex-1 min-h-0 overflow-y-auto p-4">
                  {diskConflict !== null && (
                    <div className="mb-4">
                      {/* Save was refused: the file was edited after the form
                          was seeded, and writing would revert that edit. The
                          current file is shown so neither choice acts on text
                          the user has not seen.
                          No hand-off: the form holds the only copy of the draft.
                          No dismiss either: Save stays off until the user picks
                          which version to keep. */}
                      <ErrorNotice
                        title={i18nT('pages.overview.skillsTab.disk_conflict_title')}
                        message={i18nT('pages.overview.skillsTab.disk_conflict_message')}
                        messagePlacement="below"
                        testId="skill-disk-conflict"
                        footer={
                          <>
                            <div className="text-[12px] font-semibold mt-1 mb-1" id="skill-disk-conflict-current-label">{i18nT('pages.overview.skillsTab.disk_conflict_current_label')}</div>
                            {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- keyboard users must be able to scroll the current file. */}
                            <pre role="region" aria-labelledby="skill-disk-conflict-current-label" tabIndex={0} data-testid="skill-disk-conflict-current" className="max-h-48 overflow-auto whitespace-pre-wrap break-words text-[12px] font-mono text-text bg-bg-elevated border border-border rounded-md p-2 mb-2">{diskConflict.content}</pre>
                            <div className="flex gap-2 flex-wrap">
                              <Btn disabled={updateSkill.isPending} onClick={() => resolveConflict(selectedSkill.key, true)}>{i18nT('pages.overview.skillsTab.disk_conflict_discard')}</Btn>
                              <Btn disabled={updateSkill.isPending} onClick={() => resolveConflict(selectedSkill.key, false)}>{i18nT('pages.overview.skillsTab.disk_conflict_keep')}</Btn>
                            </div>
                          </>
                        }
                      />
                    </div>
                  )}
                  <SkillForm key={formGen} data={formData} onChange={setFormData} hideIdentity />
                </div>
              </div>
            ) : (
              <div className="flex flex-col h-full min-h-0">
                {/* Detail header: name, source badge, Edit/Delete (Kiro Crew skills folder only) */}
                {/* Own row, same reason as the edit header: Edit and Delete
                    already fill this row's two-control budget. */}
                {isMobile && (
                  <div className="px-4 pt-2.5 shrink-0">
                    <ListDetailBack label={i18nT('pages.overview.skillsTab.skills')} onBack={closeDetail} />
                  </div>
                )}
                <div className="flex items-center justify-between gap-2 flex-wrap px-4 py-2.5 border-b border-border shrink-0">
                  <div className="flex items-center gap-2 min-w-0">
                    <span className="text-sm font-bold text-text-strong truncate">{displayName(selectedSkill)}</span>
                    {sourceLabel(selectedSkill.source) && (
                      <span className={`text-[11px] px-1.5 py-[1px] rounded-full font-bold shrink-0 ${selectedSkill.source === 'package' ? 'bg-aim-subtle text-aim border border-aim/30' : 'bg-bg-elevated text-muted border border-border'}`}>{sourceLabel(selectedSkill.source)}</span>
                    )}
                  </div>
                  {canEditSkill(selectedSkill) && (
                    <div className="flex gap-2 shrink-0">
                      {/* Entering the editor retires a delete banner the user
                          can SEE right now (Edit is only reachable from the
                          non-editing branch, where the banner gate is open) —
                          the same acknowledged-by-navigation rule as a row
                          click. A failure arriving later, while the editor is
                          open, is retained instead and displays after close. */}
                      <Btn disabled={seeding} onClick={() => { void beginEdit(selectedSkill.key) }}>{i18nT('pages.overview.skillsTab.edit')}</Btn>
                      {/* isPending gate: two overlapping deletes cross their
                          hook-level callbacks — the first delete's onSuccess
                          would clear the second's failure notice, and the
                          optimistic snapshots would restore each other's
                          rows. One delete at a time, like the create modal. */}
                      <Btn danger disabled={deleteSkill.isPending} onClick={async () => {
                        if (deleteSkill.isPending) return
                        const key = selectedSkill.key
                        const ok = await confirm({
                          title: i18nT('pages.overview.skillsTab.delete'),
                          body: <p className="m-0" style={{ overflowWrap: 'anywhere' }}>{i18nT('pages.overview.skillsTab.delete_confirm', { name: key })}</p>,
                          confirmLabel: i18nT('pages.overview.skillsTab.delete'),
                        })
                        if (ok) deleteSkill.mutate(key)
                      }}>{i18nT('pages.overview.skillsTab.delete')}</Btn>
                    </div>
                  )}
                </div>
                {editReadError && (
                  <div className="px-4 pt-2.5 shrink-0">
                    <ErrorNotice askAgent title={i18nT('pages.overview.skillsTab.edit_read_failed_title')} message={editReadError} messagePlacement="below" onDismiss={() => setEditReadError('')} testId="skill-edit-read-failure" />
                  </div>
                )}
                {/* Keyed like the browser below: the row's pending and error
                    state belongs to one skill and must not follow the
                    selection to the next. */}
                <InjectionRow key={selectedSkill.key} skill={selectedSkill} />
                <div className="flex-1 min-h-0 p-3">
                  <SkillDirectoryBrowser key={selectedSkill.key} skillKey={selectedSkill.key} skill={selectedSkill} />
                </div>
              </div>
            )}
          </div>}
        </div>
      )}
    </Card>

    {/* Multi-provider Skill Browser Modal */}
    <SkillBrowserModal open={skillBrowserOpen} onClose={() => setSkillBrowserOpen(false)} />
  </>)
}


/** The full-content-vs-pointer control for one skill, with the cost that makes
 *  the choice informed.
 *
 *  Applies immediately on flip and refetches, matching the poolable-MCP-server
 *  row rather than the surrounding Edit/Save flow: it is a single boolean whose
 *  new state is visible at once and whose undo is one more click.
 *
 *  Rendered only for a skill the matcher can actually fire and the dashboard can
 *  write — see `canControlInjection`. */
function InjectionRow({ skill }: { skill: Skill }) {
  const qc = useQueryClient()
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  if (!canControlInjection(skill)) return null

  const inject = skill.inject_on_trigger !== false
  const size = skill.size_bytes ?? 0
  const deliveries = skill.deliveries ?? null
  const spent = deliveries !== null && size ? deliveries * size : null

  const flip = async (next: boolean) => {
    setError(null)
    setPending(true)
    try {
      await api.setSkillInjectOnTrigger(skill.key, next)
    } catch {
      setError(i18nT('pages.overview.skillsTab.injection_update_failed'))
      setPending(false)
      return
    }
    // Await the refetch before clearing pending: invalidateQueries resolves once
    // the active query has refetched, and releasing the control earlier would
    // briefly render the stale value as interactive.
    await qc.invalidateQueries({ queryKey: ['skills'] })
    setPending(false)
  }

  return (
    <div className="px-4 py-2.5 border-b border-border shrink-0">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="text-[13px] text-text">
            {i18nT('pages.overview.skillsTab.inject_full_content_on_match')}
          </div>
          <div className="text-[11px] text-muted mt-0.5">
            {inject
              ? i18nT('pages.overview.skillsTab.injection_on_help')
              : i18nT('pages.overview.skillsTab.injection_off_help')}
          </div>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          {pending && <Loader2 size={14} className="animate-spin text-accent" />}
          <Toggle
            checked={inject}
            onChange={flip}
            disabled={pending}
            label={i18nT('pages.overview.skillsTab.inject_full_content_on_match')}
          />
        </div>
      </div>
      <div className="mt-2 text-[11px] text-muted font-mono">
        {deliveries === null
          ? i18nT('pages.overview.skillsTab.size_no_deliveries', { size: fmtBytes(size) })
          : i18nT(
              inject
                ? 'pages.overview.skillsTab.cost_line'
                : 'pages.overview.skillsTab.cost_line_frozen',
              {
                size: fmtBytes(size),
                deliveries: String(deliveries),
                chars: fmtCompact(spent ?? 0),
              },
            )}
      </div>
      {error && <div className="text-[11px] text-danger mt-1.5">{error}</div>}
    </div>
  )
}

/** Pending review queue for auto-generated skill candidates. *  Self-contained: its own query + approve/dismiss mutations, so it can be
 *  dropped into the Skills tab without touching the main list logic. Renders
 *  nothing when the queue is empty. Each row can be expanded to review the
 *  full SKILL.md body and any bundled script contents BEFORE approving. */
interface PendingSkill {
  slug: string
  name: string
  description: string
  has_scripts: boolean
  /** 'new' (default) or 'update' — an update proposal against a live skill. */
  kind?: string
  /** For updates: the live skill this proposes to change (e.g. 'auto/deploy'). */
  target?: string | null
  base_version?: number | null
  /** Staging timestamp — with slug, the candidate's identity for refusal
   *  bookkeeping (a re-staged slug carries a new created_at). */
  created_at?: string
  /** Server-computed verdict for the bundled scripts (issue #10861): lets the
   *  card warn BEFORE the click that Approve cannot succeed as-is. */
  script_validation?: SkillScriptValidation
}
interface AuditRelatedSkill {
  target: string
  classification: SkillAuditCluster['classification']
  score: number
}

// On a pending row the named skill is the live one, so "subsumed" is phrased
// from its side: the live skill covers this candidate.
const RELATED_CLASSIFICATION_KEY = {
  duplicate: 'pages.overview.skillsTab.audit_duplicate',
  subsumed: 'pages.overview.skillsTab.audit_covers_candidate',
  overlapping: 'pages.overview.skillsTab.audit_overlapping',
} as const
interface PendingDetail {
  name: string
  content: string
  scripts: { filename: string; content: string }[]
  /** Update-only approval preview (server-computed; null if target is gone). */
  diff?: string | null
  live_body?: string | null
  proposed_body?: string | null
  from_version?: number | null
  to_version?: number | null
  /** True when the live skill advanced past the version this was merged from. */
  stale_base?: boolean
  script_validation?: SkillScriptValidation
  /** sha256 of the candidate as this read served it. Approve sends it back and
   *  the server refuses (409 `pending_skill_changed`) if the file moved since. */
  content_sha256?: string
}

/** A refused approve, parsed from the ApiError body (code + findings report). */
interface ApproveRefusal {
  code?: string
  reason?: string
  message: string
  report: Record<string, string[]>
  /** The journaled structured report for the ORIGINAL server message, so the
   *  ErrorNotice Ask-agent hand-off keeps endpoint/status context even though
   *  the displayed message is localized (journal lookup keys on the exact
   *  message text, which the localized string would miss). */
  journal?: ErrorReport
  /** created_at of the candidate the refusal belongs to — a re-staged slug
   *  carries a new timestamp, which is what evicts a stale refusal. */
  candidateCreatedAt?: string
}

/** Per-file validator findings, shared by the pre-approval warning and the
 *  post-click refusal so both show the same evidence. */
function ValidationFindings({ report }: { report: Record<string, string[]> }) {
  const files = Object.keys(report)
  if (files.length === 0) return null
  return (
    <ul className="mt-1 space-y-1">
      {files.map(fn => (
        <li key={fn} className="text-[11px]">
          <span className="font-semibold">{fn}</span>
          <ul className="list-disc ml-4">
            {report[fn].map((f, i) => <li key={i}>{f}</li>)}
          </ul>
        </li>
      ))}
    </ul>
  )
}

function PendingCandidateRow({ p, autoOpen, approveRefusal, approving = false, mixedQueue, olderUpdates = [], hasNewer, related, onApprove, onDismiss, onOpenRelated }: {
  p: PendingSkill
  /** True when a notification deep-linked at THIS candidate (?review=<slug>). */
  autoOpen?: boolean
  /** Why the last Approve click on THIS row was refused, when it was. */
  approveRefusal?: ApproveRefusal
  /** True while this row's approve request is in flight. */
  approving?: boolean
  /** True when the queue holds a flagged candidate — the only shape where the
      disabled fade can be misread as a validation state. */
  mixedQueue?: boolean
  /** Updates to the same live skill staged before this one. Approving this
      one moves the live skill past their base, so none of them can be
      approved afterwards; the row offers to dismiss them with the approval. */
  olderUpdates?: PendingSkill[]
  /** True when a later update to the same live skill is queued. */
  hasNewer?: boolean
  related: AuditRelatedSkill[]
  onApprove: (slug: string, contentSha256: string, alsoDismiss: string[]) => void
  onDismiss: (slug: string, contentSha256?: string) => void
  onOpenRelated: (pendingSlug: string, target: string) => void
}) {
  const { confirm, confirmDialog } = useConfirm()
  const [open, setOpen] = useState(false)
  // Off by default: Approve on its own does exactly what it always did.
  const [dismissOlder, setDismissOlder] = useState(false)
  const dismissOlderId = useId()
  const rowRef = useRef<HTMLDivElement>(null)
  // Deliberately an effect and not a `useState(autoOpen)` initializer: the panel
  // latches the deep-linked slug in an effect of its own, so `autoOpen` can flip
  // to true on a re-render AFTER this row already mounted (the queue renders
  // from cache before that latch lands). An initializer would have run once,
  // with the wrong value, and the deep link would open nothing. Depending only
  // on `autoOpen` -- which only ever goes true then false (the panel clears the
  // latch when the user approves or dismisses this row), and whose false pass is
  // a no-op thanks to the early return -- also means a user who collapses the
  // row is not fought by a re-opening effect.
  useEffect(() => {
    if (!autoOpen) return
    setOpen(true)
    rowRef.current?.scrollIntoView({ block: 'center', behavior: 'smooth' })
  }, [autoOpen])
  const isUpdate = p.kind === 'update'
  const {
    data: detail,
    fetchStatus: detailFetchStatus,
    error: detailReadError,
  } = useQuery<PendingDetail>({
    queryKey: ['skills-pending-detail', p.slug],
    queryFn: () => api.skillPendingDetail(p.slug),
    enabled: open,
    // The candidate is a file an agent can rewrite, and no push follows, so the
    // global staleTime: Infinity served the first-open body until a reload.
    staleTime: 0,
  })
  return (
    <div
      id={`pending-skill-row-${p.slug}`}
      ref={rowRef}
      tabIndex={-1}
      className={`p-2 rounded-md border ${autoOpen ? 'border-accent ring-1 ring-accent' : 'border-border'}`}
    >
      {confirmDialog}
      <div className="flex items-center gap-3">
        <div className="min-w-0 flex-1">
          <div className="text-sm font-medium text-text-strong truncate">
            {p.name}
            {isUpdate && (
              <span className="ml-2 text-[10px] px-1.5 py-[1px] rounded-full bg-accent-subtle text-accent font-bold">{i18nT('pages.overview.skillsTab.update')}</span>
            )}
            {isUpdate && hasNewer && (
              /* Text, not a tooltip: it is the reason this card's Approve will
                 stop working once the newer one is approved, so it must be
                 visible on touch and to a screen reader as part of the name. */
              <span className="ml-2 text-[10px] px-1.5 py-[1px] rounded-full bg-bg-elevated text-muted border border-border font-bold">{i18nT('pages.overview.skillsTab.newer_update_exists')}</span>
            )}
            {!isUpdate && (
              /* A generated skill that does not exist yet: approving it adds a
                 skill, where an update changes one that is already live. */
              <Badge variant="ok" className="ml-2 text-[10px] px-1.5 py-[1px] font-bold font-body">{i18nT('pages.overview.skillsTab.new_candidate')}</Badge>
            )}
            {p.has_scripts && (
              /* Plain badge: the always-requires-review explanation renders as
                 visible text in the expanded panel (and the panel hint carries
                 the same caveat), so a hover title here would be a third
                 rendering of one sentence — and a tooltip BUTTON would be a
                 fourth control in the row (AUTOSDE max-two-buttons-per-row). */
              <span className="ml-2 text-[10px] px-1.5 py-[1px] rounded-full bg-warn-subtle text-warn-text font-bold">{i18nT('pages.overview.skillsTab.script')}</span>
            )}
            {p.script_validation?.ok === false && (
              /* The server will refuse Approve for this candidate as-is; warn
                 BEFORE the click. The findings render in the expanded panel.
                 WARN amber, not danger red: this is a prediction, and red is
                 reserved for refusals that already happened — a mixed panel
                 otherwise stacks five red surfaces at once. */
              <span className="ml-2 text-[10px] px-1.5 py-[1px] rounded-full bg-warn-subtle text-warn-text font-bold">{i18nT('pages.overview.skillsTab.fails_validation')}</span>
            )}
          </div>
          <div className="text-[12px] text-muted truncate">
            {isUpdate && p.target
              ? i18nT('pages.overview.skillsTab.adds_new_requirements_to', { target: p.target, description: p.description })
              : p.description}
          </div>
        </div>
        <Btn aria-expanded={open} onClick={() => setOpen(o => !o)}>{open ? i18nT('pages.overview.skillsTab.hide') : i18nT('pages.overview.skillsTab.review')}</Btn>
        {/* An update whose target was archived/removed after staging has nothing
            to apply, and a stale update (live moved on since the merge) would
            replace the newer approved content — the backend refuses both, so keep
            the button disabled and let the expanded panel explain. */}
        {(() => {
          // The re-read is a background one, so the old body is still on screen
          // while it flies -- and stays there when it fails. Either way what is
          // shown is not known to be the file Approve would promote.
          const detailUnconfirmed = detailFetchStatus !== 'idle' || !!detailReadError
          const approveDisabled = !open || !detail || !detail.content_sha256 || detailUnconfirmed || (isUpdate && (!detail.diff || !!detail.stale_base))
          const approve = (
            <Btn
              /* Non-primary while the candidate is flagged AND the button is
                 enabled: a bright primary button beside "approving will be
                 refused" reads as a mixed signal. The demotion applies only to
                 the ENABLED state — a disabled Approve keeps the primary
                 styling so both rows' disabled buttons render identically
                 (grey-vs-faded-purple on a mixed queue read as two different
                 controls). It stays ENABLED when flagged — the server is the
                 authority and a fixed script can be retried — and the visible
                 hint under the row header says so in plain words. No `title`
                 for the flagged state: it would restate that visible hint. */
              primary={approveDisabled || p.script_validation?.ok !== false}
              /* Collapsed, aria-disabled rather than disabled: a disabled
                 button gets no hover or focus, so its tip could never say
                 that Review comes first. The click guard below holds it, and
                 the aria-disabled classes repeat a disabled primary's look.
                 Busy while this row's approval runs: a second click would hit
                 a candidate the first one already consumed and answer 404.
                 This prop replaces Btn's own busy aria-disabled, so it names
                 `approving` too. */
              aria-disabled={!open || approving || undefined}
              busy={approving}
              disabled={open && approveDisabled}
              className="aria-disabled:bg-bg-hover aria-disabled:text-muted aria-disabled:border-transparent aria-disabled:shadow-none aria-disabled:opacity-60 aria-disabled:cursor-not-allowed aria-disabled:active:scale-100"
              onClick={() => {
                if (approveDisabled || !detail?.content_sha256) return
                onApprove(p.slug, detail.content_sha256, dismissOlder ? olderUpdates.map(o => o.slug) : [])
              }}
            >{i18nT('pages.overview.skillsTab.approve')}</Btn>
          )
          return open ? approve : <HoverTip label={i18nT('pages.overview.skillsTab.approve_review_first')}>{approve}</HoverTip>
        })()}
        <Btn danger onClick={async () => {
          const slug = p.slug
          const contentSha256 = detail?.content_sha256
          const ok = await confirm({
            title: i18nT('pages.overview.skillsTab.dismiss'),
            body: <p className="m-0" style={{ overflowWrap: 'anywhere' }}>{i18nT('pages.overview.skillsTab.dismiss_confirm', { name: p.name })}</p>,
            confirmLabel: i18nT('pages.overview.skillsTab.dismiss'),
          })
          if (ok) onDismiss(slug, contentSha256)
        }}>{i18nT('pages.overview.skillsTab.dismiss')}</Btn>
      </div>
      {p.script_validation?.ok === false && approveRefusal?.code !== 'script_validation_failed' && (
        /* Visible everywhere the flagged badge is, collapsed AND expanded:
           the warning box's heading is now the neutral "Validation findings"
           (one heading across both its states), so this hint is the ONE place
           the refusal prediction + fix-then-retry action renders — no longer
           a duplicate of the box summary. Hover titles are invisible to
           touch/keyboard, so it is text. Suppressed while THIS row's
           validation-refusal notice is mounted: that notice ends with the
           same fix-then-approve instruction, and one card must not give the
           same order twice. */
        <div className="mt-1 text-[11px] text-muted">
          {i18nT('pages.overview.skillsTab.approve_flagged_hint')}
        </div>
      )}
      {isUpdate && hasNewer && p.target && (
        /* Why this card stops being approvable: approving the newer update
           moves the live skill past the version this one was merged from,
           and the server then refuses it. Visible text, beside the label. */
        <div className="mt-1 text-[11px] text-muted" style={{ overflowWrap: 'anywhere' }}>
          {i18nT('pages.overview.skillsTab.newer_update_hint', { target: p.target })}
        </div>
      )}
      {!open && mixedQueue && (
        /* Every collapsed row's Approve is disabled until Review opens the
           detail. On a MIXED queue (a flagged row present) the faded button
           reads as a third validation state ("I can't tell why one is
           faded"), so this line names the gate. On an all-clean queue every
           Approve is identically faded — no ambiguity, no line. */
        <div className="mt-1 text-[11px] text-muted">
          {i18nT('pages.overview.skillsTab.approve_review_first')}
        </div>
      )}
      {approveRefusal && (
        <div className="mt-2">
          {/* Rendered OUTSIDE the expand gate: the refused click must explain
              itself even on a collapsed row — a silent no-op is the bug this
              exists to fix (issue #10861).

              The refusal's per-file findings ride INSIDE the notice as its
              footer, never beside it. They originate in the rejected request's
              422 body, and `errors-use-error-notice` decides by where a value
              COMES FROM, not how it is drawn: the same findings in a bare
              `<ul>` (or in a danger-tinted box of our own) are a second,
              hand-rolled error surface that throws away the endpoint/status
              context the notice recovers for the agent hand-off. One failure,
              one surface. */}
          <ErrorNotice
            message={approveRefusal.message}
            report={approveRefusal.journal}
            askAgent
            askAgentLabel={i18nT('pages.overview.skillsTab.ask_agent_about_refusal')}
            footer={
              Object.keys(approveRefusal.report).length > 0
                ? <ValidationFindings report={approveRefusal.report} />
                : undefined
            }
          />
        </div>
      )}
      {open && detailReadError && (
        /* The read that would confirm this candidate failed, so Approve is held
           and the panel below is the last good read rather than the file.
           `pending_skill_unreadable` is the one failure whose server prose a
           user cannot act on: the candidate is still listed, so the generic
           notice would leave them clicking a row that keeps 404ing. The
           translated copy names the state and the action that applies. */
        <div className="mt-2">
          <ErrorNotice
            message={
              parseErrorCode((detailReadError as { body?: string }).body ?? '')
                === 'pending_skill_unreadable'
                ? i18nT('pages.overview.skillsTab.detail_unreadable')
                : detailReadError.message
            }
            /* The journal is keyed on the API's own message text, so the
               localized sentence above would miss it and the hand-off would
               carry the sentence alone -- no endpoint, status, code or body.
               Look the report up by the ORIGINAL message, as the sibling
               notices in GitPanel and MobileConnectModal do. */
            report={findReport(detailReadError.message)}
            askAgent
            askAgentLabel={i18nT('pages.overview.skillsTab.ask_agent_about_failure')}
          />
        </div>
      )}
      {related.length > 0 && (
        <div className="mt-2 text-[11px] text-muted">
          <div>{i18nT('pages.overview.skillsTab.related_skills')}:</div>
          <ul className="mt-0.5 space-y-1">
            {related.map(item => (
              <li key={item.target} className="min-w-0">
                {/* The shared Btn, restyled as a text link: twMerge lets these
                    classes override its padding, border and background. */}
                <Btn
                  type="button"
                  className="inline-block max-w-full truncate rounded-none border-0 bg-transparent p-0 text-left text-[11px] text-accent underline underline-offset-2 hover:border-0 hover:bg-transparent hover:text-text-strong active:scale-100"
                  title={item.target}
                  onClick={() => onOpenRelated(p.slug, item.target)}
                >
                  <span translate="no">{item.target}</span>{' '}
                  <span className="text-muted">
                    ({i18nT(RELATED_CLASSIFICATION_KEY[item.classification])})
                  </span>
                </Btn>
              </li>
            ))}
          </ul>
        </div>
      )}
      {open && detail && (
        <div className="mt-2 space-y-2">
          {isUpdate && olderUpdates.length > 0 && !!detail.diff && !detail.stale_base && (
            /* Approving this update moves the live skill past the base every
               older update was merged from, so the server refuses each of them
               afterwards and they would sit in the queue until dismissed one by
               one. The offer names them, is off by default, and runs only after
               the approval succeeds, through the same dismiss the cards use. */
            <div className="text-[11px] p-2 rounded bg-bg-elevated border border-border">
              <label htmlFor={dismissOlderId} className="flex items-center gap-2 cursor-pointer text-text">
                <Checkbox
                  id={dismissOlderId}
                  checked={dismissOlder}
                  onChange={e => setDismissOlder(e.target.checked)}
                />
                {i18nT('pages.overview.skillsTab.also_dismiss_older_updates', { count: olderUpdates.length, target: p.target ?? '' })}
              </label>
              <div className="mt-1 ml-6 text-muted" style={{ overflowWrap: 'anywhere' }}>
                {i18nT('pages.overview.skillsTab.older_updates_removed', { names: fmtList(olderUpdates.map(o => o.name)) })}
              </div>
            </div>
          )}
          {(detail.script_validation?.ok === false || p.script_validation?.ok === false)
            && approveRefusal?.code !== 'script_validation_failed' && (
            /* Pre-approval PREDICTION: the server will refuse this candidate
               as-is. Approve stays clickable — the server is the authority —
               but the user learns before the click, with the findings.

               Nothing here has failed yet, so this is a warning and must NOT
               be dressed as an error (`errors-use-error-notice` excludes
               status about something that has not failed) — hence one tone,
               `warn`, and one source, the poll-time verdict.

               Withdrawn once the validation refusal itself is showing: the
               prediction has been superseded by the outcome it predicted, and
               the notice above carries the live 422 findings. Keeping both
               would put a poll-time snapshot beside findings the server just
               computed on the live tree — two lists that can disagree, with
               the stale one indistinguishable from the fresh one. A refusal
               with any OTHER code has not superseded the prediction, so the
               box stays. */
            <details className="text-[11px] p-2 rounded border border-border bg-warn-subtle text-warn-text">
              <summary className="cursor-pointer font-semibold">
                {i18nT('pages.overview.skillsTab.validation_findings')}
              </summary>
              <ValidationFindings
                report={(detail.script_validation ?? p.script_validation)?.report ?? {}}
              />
              {/* The hint promises "fix them" — this hand-off is the fix path
                  the panel itself offers, BEFORE the click the UI predicts
                  will be refused (post-refusal help alone forces a doomed
                  click to reach it). Deliberately not ErrorNotice: nothing
                  has failed yet, and the rule forbids dressing a warning as
                  an error. Gated on no-refusal: once a refusal notice mounts
                  beside this box it carries its own hand-off, and two links a
                  few pixels apart with the same target read as different
                  actions. */}
              {!approveRefusal && (
                <div className="mt-1">
                  <AskAgentButton
                    message={`${i18nT('pages.overview.skillsTab.candidate_fails_validation_warning')} (${p.name})`}
                    label={i18nT('pages.overview.skillsTab.ask_agent_about_findings')}
                    tone="warn"
                  />
                </div>
              )}
            </details>
          )}
          {p.has_scripts && (
            /* Scripts are a hard security boundary: a script-bearing candidate
               stages for manual review even with skills.approval_required off.
               Without this note a user who disabled approval sees the row and
               has no idea why the setting "didn't work". */
            <div className="text-[11px] p-2 rounded bg-warn-subtle text-warn-text border border-border">
              {i18nT('pages.overview.skillsTab.scripts_always_require_review')}
            </div>
          )}
          {isUpdate && detail.stale_base && (
            <div className="text-[11px] p-2 rounded bg-warn-subtle text-warn-text border border-border">
              {i18nT('pages.overview.skillsTab.this_skill_changed_after_this_update_was_written')}
            </div>
          )}
          {isUpdate && detail.diff ? (
            <>
              <div className="text-[11px] font-semibold text-muted">
                {i18nT('pages.overview.skillsTab.proposed_change')}{detail.from_version != null && detail.to_version != null
                  ? ` ${i18nT('pages.overview.skillsTab.version_range', { from: detail.from_version, to: detail.to_version })}`
                  : ''}
              </div>
              <DiffBlock code={detail.diff} complete />
            </>
          ) : isUpdate ? (
            <div className="text-[11px] p-2 rounded bg-bg-elevated border border-border text-muted">
              {i18nT('pages.overview.skillsTab.the_skill_this_update_targets_no_longer_exists_s')}
            </div>
          ) : (
            <>
              <div className="text-[11px] font-semibold text-muted">{i18nT('pages.overview.skillsTab.skill_md')}</div>
              <pre className="text-[11px] whitespace-pre-wrap max-h-64 overflow-auto p-2 rounded bg-bg-elevated border border-border">{detail.content}</pre>
            </>
          )}
          {(detail.scripts ?? []).map(s => (
            <div key={s.filename}>
              <div className="text-[11px] font-semibold text-warn">{i18nT('pages.overview.skillsTab.scripts')}{s.filename}</div>
              <pre className="text-[11px] whitespace-pre-wrap max-h-64 overflow-auto p-2 rounded bg-bg-elevated border border-border">{s.content}</pre>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

function PendingSkillsPanel({
  sort = 'default',
  onOpenAudit,
  askAgent = true,
}: {
  sort?: SkillSort
  onOpenAudit: (pendingSlug: string, target: string) => void
  /** False while the tab holds an unsaved draft the Ask-agent hand-off would discard. */
  askAgent?: boolean
}) {
  const { confirm, confirmDialog, confirmOpen } = useConfirm()
  const qc = useQueryClient()
  // Shared ['skills'] cache (same key/fn as the tab's own list): read-only
  // here, resolving a not-found notice's "approved or dismissed" — whether a
  // vanished candidate reappeared below as an approved skill. isFetching gates
  // the resolution so a stale cache cannot briefly claim "dismissed"
  // mid-refetch, and isError withholds it entirely: a FAILED fetch defaults
  // `data` to [], and an empty-by-error list must not be read as "not
  // approved" — with no trustworthy answer the hedging message stands.
  const {
    data: liveSkills = [],
    isFetching: liveSkillsFetching,
    isError: liveSkillsError,
  } = useQuery<Skill[]>({
    queryKey: ['skills'],
    queryFn: () => api.skills(),
    // Not the global staleTime: Infinity. Approvals and dismissals happen
    // elsewhere with no push, so a page-lifetime list would answer the
    // not-found question wrongly. Same freshness as the tab's own list; the
    // focus refetch this opts into is accepted — this read holds no draft.
    staleTime: 0,
    refetchOnMount: 'always',
  })
  const [params, setParams] = useSearchParams()
  const reviewParam = params.get('review')
  // Latch the deep-linked slug, then strip it from the URL. Reading the param
  // directly on every render would keep the highlight alive forever, and once
  // the candidate is approved the same param would render the "no longer
  // awaiting review" notice for work the user had just finished.
  const [reviewSlug, setReviewSlug] = useState<string | null>(null)
  useEffect(() => {
    if (!reviewParam) return
    // Evict this slug's cached detail BEFORE latching. The latch auto-expands
    // the row, and the detail query would otherwise serve a cache entry from an
    // EARLIER candidate that reused the same slug (30s global staleTime, 5min
    // gcTime) -- while `Approve` is enabled on `!!detail`, so the user could
    // approve content they never saw. Both mutations already evict this key for
    // the same reason; the deep link is a third entry point that displays detail
    // without a user click, and it arrives from a notification that fires when a
    // candidate is STAGED, which is exactly the slug-reuse case.
    qc.removeQueries({ queryKey: ['skills-pending-detail', reviewParam] })
    setReviewSlug(reviewParam)
    setParams(prev => {
      const next = new URLSearchParams(prev)
      next.delete('review')
      return next
    }, { replace: true })
  }, [reviewParam, setParams, qc])
  const { data, isSuccess } = useQuery<{ pending: PendingSkill[] }>({
    queryKey: ['skills-pending'],
    queryFn: () => api.skillsPending(),
    // Skills tab is conditionally mounted (CapabilitiesPage), so it remounts on
    // every open. Fetch fresh on each mount (overriding the 30s global
    // staleTime) so a just-staged candidate appears immediately instead of
    // after the cached list expires; the interval stays as a live backstop.
    refetchInterval: 30000,
    staleTime: 0,
    refetchOnMount: 'always',
  })
  // Stable identity per fetch: the prune effect below depends on this, and a
  // fresh array every render would re-run it continuously.
  const pending: PendingSkill[] = useMemo(() => data?.pending ?? [], [data])
  // Display order only: candidates carry no usage, so only Newest first
  // reorders them; every lookup by slug keeps reading `pending`.
  const shownPending = useMemo(
    () => (sort === 'created' ? sortByCreated(pending, pendingCreatedAt) : pending),
    [pending, sort],
  )
  const { data: auditData, error: auditError } = useQuery<{ clusters: SkillAuditCluster[] }>({
    queryKey: ['skills-audit'],
    queryFn: () => api.skillsAudit(),
    enabled: pending.length > 0,
    staleTime: 0,
  })
  const relatedBySlug = useMemo(() => {
    const result = new Map<string, AuditRelatedSkill[]>()
    for (const cluster of auditData?.clusters ?? []) {
      const byId = new Map(cluster.members.map(member => [member.id, member]))
      for (const relation of cluster.relations) {
        const pair = relation.members.map(id => byId.get(id)).filter(Boolean) as SkillAuditMember[]
        const pendingMember = pair.find(member => member.kind === 'pending')
        const liveMember = pair.find(member => member.kind === 'live')
        if (!pendingMember?.slug || !liveMember) continue
        const items = result.get(pendingMember.slug) ?? []
        items.push({
          target: liveMember.name,
          classification: relation.classification,
          score: relation.score,
        })
        result.set(pendingMember.slug, items)
      }
    }
    for (const items of result.values()) {
      items.sort((left, right) => right.score - left.score || left.target.localeCompare(right.target, 'en'))
    }
    return result
  }, [auditData])
  // Why the last Approve click was refused, per slug. Server prose stays out of
  // the UI: the coded body picks a catalog message, and the findings report
  // renders next to the card so the user learns WHAT was flagged.
  const [approveRefusals, setApproveRefusals] = useState<Record<string, ApproveRefusal>>({})
  // Panel-level failure notices — anything that must survive a row unmount.
  // Dismiss/dismissAll have no per-row home for an error (dismissAll has no
  // row; a failed dismiss leaves its row right below), and a not-found approve
  // refusal triggers a refetch that REMOVES the row, which would silently eat
  // a per-row notice and read as success. Cleared when a retry starts,
  // replaced on the next failure, rendered through ErrorNotice so the
  // Ask-agent hand-off keeps the journaled endpoint/status context
  // (errors-use-error-notice). `about` records which candidate the notice
  // describes (slug + created_at when known), so the prune effect below can
  // evict a notice whose subject was RESTAGED — without it, a "no longer
  // pending" notice would sit above the replacement candidate it is not about.
  const [panelError, setPanelError] = useState<{
    message: string
    journal?: ReturnType<typeof findReport>
    about?: { slug: string; name?: string; createdAt?: string }
    /** Set for a not-found notice: the candidate left the queue by approval
     *  OR dismissal, and the live Skills list (refetched by the same error
     *  branch) can resolve WHICH. `message` hedges ("approved or dismissed")
     *  because the server's 404 cannot say; once the live list settles the
     *  render below REPLACES it with the matching sentence here, so the panel
     *  states the outcome once instead of hedging and then answering itself
     *  underneath. The hedge stays only while the fetch is pending or failed —
     *  the two states in which the app genuinely does not know. */
    resolved?: { approved: string; dismissed: string }
  } | null>(null)
  // A refusal dies with its candidate however the candidate leaves — this
  // session's actions clear it directly, and this prune covers out-of-band
  // resolution (another tab, TTL prune). Identity is slug + created_at: a
  // dismissal and same-slug restage BETWEEN polls keeps the slug in the list,
  // so the timestamp mismatch is what evicts the old candidate's refusal.
  useEffect(() => {
    if (!isSuccess) return
    setApproveRefusals(prev => {
      const live = new Map(pending.map(p => [p.slug, p.created_at]))
      const stale = Object.keys(prev).filter(k => {
        if (!live.has(k)) return true
        const recorded = prev[k].candidateCreatedAt
        const current = live.get(k)
        return Boolean(recorded && current && recorded !== current)
      })
      if (stale.length === 0) return prev
      const next = { ...prev }
      for (const k of stale) delete next[k]
      return next
    })
    // Same eviction rule for the panel notice: it must SURVIVE the refetch
    // that removed its subject (that is its purpose), but not a refetch that
    // brings the subject BACK — a slug present again, under a different
    // created_at when both sides are known, is a restaged candidate the old
    // notice is not about.
    setPanelError(prev => {
      if (!prev?.about) return prev
      const current = pending.find(p => p.slug === prev.about!.slug)
      if (!current) return prev
      if (prev.about.createdAt && current.created_at && prev.about.createdAt === current.created_at) {
        return prev
      }
      return null
    })
  }, [pending, isSuccess])
  // The approve card's "Also dismiss N older updates": runs after the approval
  // succeeds, through the same endpoint Dismiss all uses, scoped to the slugs
  // the card named when it was clicked so a later arrival is never included.
  const dismissOlder = useMutation({
    mutationFn: (slugs: string[]) => api.dismissAllPendingSkills(slugs),
    onError: (err) => {
      setPanelError({
        message: i18nT('pages.overview.skillsTab.dismiss_failed_generic', {
          reason: i18nT('pages.overview.skillsTab.dismiss_failed_reason_uncoded'),
        }),
        journal: findReport(err instanceof Error ? err.message : undefined),
      })
      qc.invalidateQueries({ queryKey: ['skills-pending'] })
    },
    onSuccess: (_data, slugs) => {
      setApproveRefusals(prev => {
        if (!slugs.some(s => s in prev)) return prev
        const next = { ...prev }
        for (const s of slugs) delete next[s]
        return next
      })
      if (reviewSlug && slugs.includes(reviewSlug)) setReviewSlug(null)
      for (const s of slugs) qc.removeQueries({ queryKey: ['skills-pending-detail', s] })
      qc.invalidateQueries({ queryKey: ['skills-pending'] })
    },
  })
  const approve = useMutation({
    mutationKey: APPROVE_PENDING_KEY,
    mutationFn: ({ slug, contentSha256 }: { slug: string; contentSha256: string; alsoDismiss?: string[] }) =>
      api.approvePendingSkill(slug, contentSha256),
    onMutate: ({ slug }) => {
      // A retry starts clean; a stale refusal must not outlive the click that
      // supersedes it. The panel-level notice is cleared ONLY when it is about
      // THIS candidate: approving row A must not erase an unresolved failure
      // notice about row B — the user loses the only record of a failure they
      // have not acted on yet.
      setPanelError(prev => (prev?.about?.slug === slug ? null : prev))
      setApproveRefusals(prev => {
        if (!(slug in prev)) return prev
        const next = { ...prev }
        delete next[slug]
        return next
      })
    },
    onError: (err, { slug }) => {
      let code: string | undefined
      let reason: string | undefined
      const report: Record<string, string[]> = {}
      // Duck-typed on `body` rather than `instanceof ApiError`, matching the
      // convention documented in api/apiError.ts: the suites mock api/client
      // wholesale, and a class check against a mocked module cannot match.
      const body = (err as { body?: unknown }).body
      if (typeof body === 'string' && body) {
        code = parseErrorCode(body)
        try {
          const parsed = JSON.parse(body) as { reason?: unknown; report?: unknown }
          if (typeof parsed.reason === 'string') reason = parsed.reason
          if (parsed.report && typeof parsed.report === 'object') {
            for (const [fn, findings] of Object.entries(parsed.report as Record<string, unknown>)) {
              if (Array.isArray(findings)) report[fn] = findings.map(String)
            }
          }
        } catch { /* non-JSON body: fall through to the generic message */ }
      }
      const message =
        code === 'script_validation_failed'
          ? i18nT('pages.overview.skillsTab.approve_failed_script_validation')
          : code === 'live_skill_exists'
            ? i18nT('pages.overview.skillsTab.approve_failed_live_exists')
            : code === 'pending_skill_changed'
            ? i18nT('pages.overview.skillsTab.approve_failed_changed')
            : code === 'pending_skill_not_found'
              ? i18nT('pages.overview.skillsTab.approve_failed_not_found')
              : i18nT('pages.overview.skillsTab.approve_failed_generic', {
                  // Catalog fallback for uncoded failures, matching the
                  // dismiss path: raw server/exception prose stays in the
                  // journal for the Ask-agent hand-off, never in the notice.
                  reason:
                    reason ||
                    (code
                      ? code
                      : i18nT('pages.overview.skillsTab.dismiss_failed_reason_uncoded')),
                })
      setApproveRefusals(prev => ({
        ...prev,
        [slug]: {
          code,
          reason,
          message,
          report,
          // Keyed by the ORIGINAL message apiFailure journaled, not the
          // localized one we display.
          journal: findReport(err instanceof Error ? err.message : undefined),
          candidateCreatedAt: pending.find(p => p.slug === slug)?.created_at,
        },
      }))
      // The file changed after the read the user approved: read it again so the
      // panel shows what is on disk now; Approve waits for that read to land.
      if (code === 'pending_skill_changed') {
        qc.invalidateQueries({ queryKey: ['skills-pending-detail', slug] })
      }
      // A refused approve can mean the queue moved under us (approved/dismissed
      // elsewhere) — refetch so a not-found card disappears instead of lingering.
      // The refetch UNMOUNTS the row and its per-row notice with it, which
      // would read as a successful approve — so this one refusal also lands
      // panel-level, where it survives the row's removal.
      if (code === 'pending_skill_not_found') {
        const row = pending.find(p => p.slug === slug)
        const name = row?.name
        // An UPDATE candidate's outcome is NOT observable from live-list
        // membership: its target exists whether the update was applied or
        // dismissed. Resolving by the candidate name calls every approved
        // update "dismissed"; resolving by the target calls every dismissed
        // update "approved". So updates keep the honest hedge for good.
        const resolvable = row?.kind !== 'update'
        setPanelError({
          // Named when the queue still knows the candidate: the refetch below
          // removes the row, so an unnamed banner floats above nothing and
          // the reader cannot tell which item it refers to.
          message: name
            ? i18nT('pages.overview.skillsTab.approve_failed_not_found_named', { name })
            : message,
          journal: findReport(err instanceof Error ? err.message : undefined),
          about: { slug, name, createdAt: row?.created_at },
          // Only a NAMED, NEW-kind candidate can be looked up in the live
          // list; updates and the unnamed fallback keep their open wording
          // for good.
          resolved:
            name && resolvable
              ? {
                  approved: i18nT('pages.overview.skillsTab.approve_failed_not_found_approved_named', { name }),
                  dismissed: i18nT('pages.overview.skillsTab.approve_failed_not_found_dismissed_named', { name }),
                }
              : undefined,
        })
        qc.invalidateQueries({ queryKey: ['skills-pending'] })
        // Refresh the LIVE list too: "approved or dismissed elsewhere" is
        // answerable — if it was approved, the skill now appears below, which
        // is the closure the notice's sentence promises.
        qc.invalidateQueries({ queryKey: ['skills'] })
      }
    },
    onSuccess: (_data, { slug, alsoDismiss }) => {
      setApproveRefusals(prev => {
        if (!(slug in prev)) return prev
        const next = { ...prev }
        delete next[slug]
        return next
      })
      // Drop the deep-link latch when the user acts on the linked candidate
      // THEMSELVES. Without this, approving the row you arrived at makes the
      // refetch omit it, which flips reviewMissing and reports "no longer
      // awaiting review -- it was approved or dismissed" one click after the
      // user approved it; when it was the only row that sentence becomes the
      // whole panel. The notice is for a candidate resolved BEFORE you got
      // here, not for your own action.
      if (slug === reviewSlug) setReviewSlug(null)
      // Evict the per-slug detail cache so a slug re-staged after this one went
      // live can't surface the promoted candidate's stale detail.
      qc.removeQueries({ queryKey: ['skills-pending-detail', slug] })
      // Approving changes the live skill, which invalidates the diff/version of
      // every OTHER open update candidate targeting it. Without this, a sibling
      // row keeps rendering its pre-approval diff from cache.
      qc.invalidateQueries({ queryKey: ['skills-pending-detail'] })
      qc.invalidateQueries({ queryKey: ['skills-pending'] })
      qc.invalidateQueries({ queryKey: ['skills-audit'] })
      qc.invalidateQueries({ queryKey: ['skills'] })
      if (alsoDismiss && alsoDismiss.length > 0) dismissOlder.mutate(alsoDismiss)
    },
  })
  // Read from the mutation cache, not `approve.variables`: that holds only the
  // latest click, so approving a second row would free the first row's button.
  const approvingSlugs = useMutationState({
    filters: { mutationKey: APPROVE_PENDING_KEY, status: 'pending' },
    select: mutation => (mutation.state.variables as { slug: string }).slug,
  })
  const dismiss = useMutation({
    mutationFn: ({ slug, contentSha256 }: { slug: string; contentSha256?: string }) =>
      api.dismissPendingSkill(slug, contentSha256),
    onMutate: ({ slug }) => {
      // A retry starts clean; a stale failure notice must not outlive the
      // click that supersedes it — but only THIS candidate's notice: a
      // dismiss on row A is not a retry of row B's failure.
      setPanelError(prev => (prev?.about?.slug === slug ? null : prev))
    },
    onError: (err, { slug }) => {
      // Same duck-typed body handling as the approve path: a coded reason maps
      // to catalog text. An UNCODED reason is system vocabulary ("gateway
      // restarting") that means nothing to a dashboard user — the catalog
      // fallback says it plainly and suggests the retry; the raw prose stays
      // in the journal for the Ask-agent hand-off.
      let code: string | undefined
      const body = (err as { body?: unknown }).body
      if (typeof body === 'string' && body) code = parseErrorCode(body)
      // Status 404 counts as not-found even without a code: an older backend
      // (or a proxy-stripped body) must not turn the achieved-outcome path
      // into a generic server error with no refetch.
      const notFound =
        code === 'pending_skill_not_found' || (err as { status?: unknown }).status === 404
      const changed = !notFound && code === 'pending_skill_changed'
      const reason = notFound
        ? i18nT('pages.overview.skillsTab.candidate_no_longer_pending')
        : changed
          ? i18nT('pages.overview.skillsTab.dismiss_failed_reason_changed')
          : i18nT('pages.overview.skillsTab.dismiss_failed_reason_uncoded')
      // The file moved after the read the user dismissed: read it again so the
      // card shows what a retry would dismiss.
      if (changed) qc.invalidateQueries({ queryKey: ['skills-pending-detail', slug] })
      const row = pending.find(p => p.slug === slug)
      const name = row?.name ?? slug
      // Same rule as the approve path: an update's outcome is not observable
      // from live-list membership, so updates keep the honest hedge.
      const resolvable = row?.kind !== 'update'
      setPanelError({
        // Named, because the panel notice floats above ALL rows: without the
        // candidate's name a reader cannot tell which item the failure was
        // about. Renders through ErrorNotice (errors-use-error-notice):
        // the softening for the achieved-outcome case lives in the catalog
        // reason text, not in a parallel non-error render path.
        message: i18nT('pages.overview.skillsTab.dismiss_failed_named', { name, reason }),
        journal: findReport(err instanceof Error ? err.message : undefined),
        about: { slug, name, createdAt: row?.created_at },
        // Same framing ("Dismiss of X failed (reason)"), with the reason
        // resolved once the live list settles — see the approve path.
        resolved:
          notFound && resolvable
            ? {
                approved: i18nT('pages.overview.skillsTab.dismiss_failed_named', {
                  name,
                  reason: i18nT('pages.overview.skillsTab.candidate_no_longer_pending_approved'),
                }),
                dismissed: i18nT('pages.overview.skillsTab.dismiss_failed_named', {
                  name,
                  reason: i18nT('pages.overview.skillsTab.candidate_no_longer_pending_dismissed'),
                }),
              }
            : undefined,
      })
      // A not-found dismiss means the queue moved under us: refetch so the
      // stale row disappears instead of contradicting the notice above it
      // (same recovery the approve path's not-found branch performs). The
      // LIVE list refetch resolves the notice's "approved or dismissed".
      if (notFound) {
        qc.invalidateQueries({ queryKey: ['skills-pending'] })
        qc.invalidateQueries({ queryKey: ['skills'] })
      }
    },
    onSuccess: (_data, { slug }) => {
      // Same reason as approve: a dismissal the user just performed must not
      // come back as "someone resolved this already".
      if (slug === reviewSlug) setReviewSlug(null)
      // A refusal shown for this slug dies with the candidate — a later
      // re-stage that reuses the freed slug must not inherit the previous
      // candidate's refusal notice.
      setApproveRefusals(prev => {
        if (!(slug in prev)) return prev
        const next = { ...prev }
        delete next[slug]
        return next
      })
      // Evict the per-slug detail cache too, so a slug re-staged shortly after
      // dismissal can't show the dismissed candidate's stale detail (which a
      // user might then approve without seeing the replacement).
      qc.removeQueries({ queryKey: ['skills-pending-detail', slug] })
      qc.invalidateQueries({ queryKey: ['skills-pending'] })
      qc.invalidateQueries({ queryKey: ['skills-audit'] })
    },
  })
  const dismissAll = useMutation({
    mutationFn: (slugs: string[]) => api.dismissAllPendingSkills(slugs),
    onMutate: () => {
      setPanelError(null)
    },
    onError: (err) => {
      setPanelError({
        message: i18nT('pages.overview.skillsTab.dismiss_failed_generic', {
          // Catalog fallback, not raw server prose — the raw message stays in
          // the journal for the Ask-agent hand-off.
          reason: i18nT('pages.overview.skillsTab.dismiss_failed_reason_uncoded'),
        }),
        journal: findReport(err instanceof Error ? err.message : undefined),
      })
    },
    onSuccess: () => {
      setReviewSlug(null)
      setApproveRefusals({})
      qc.removeQueries({ queryKey: ['skills-pending-detail'] })
      qc.invalidateQueries({ queryKey: ['skills-pending'] })
      qc.invalidateQueries({ queryKey: ['skills-audit'] })
    },
  })
  // Only claim a deep-linked candidate is gone once the queue has actually been
  // read -- `pending` is [] while the first fetch is in flight, which would
  // otherwise flash the notice on every deep link.
  const reviewMissing = !!reviewSlug && isSuccess && !pending.some(p => p.slug === reviewSlug)
  // Without the notice a deep link from a notification whose candidate was
  // already resolved lands on a Skills tab that looks completely normal, and
  // the user is left hunting for a row that no longer exists.
  // panelError keeps the panel mounted for the same reason: a not-found
  // approve refusal empties the queue via refetch, and unmounting would eat
  // the very notice explaining why the row vanished.
  if (pending.length === 0 && !reviewMissing && !panelError) return <div className="mb-2" hidden={!confirmOpen}>{confirmDialog}</div>
  // Resolve "approved or dismissed" from the live list the same error branch
  // refetched: an approved candidate reappears there under its name. Settled
  // only once that refetch completes SUCCESSFULLY — a stale cache cannot claim
  // "dismissed" mid-refetch, and a failed fetch (data defaulted to []) must not
  // masquerade as "not approved". Until then the hedging message stands, and
  // once settled it is REPLACED (not annotated): a notice that says "approved
  // or dismissed" and then "it was dismissed" one line below reads as the
  // panel contradicting itself.
  const panelOutcome =
    panelError?.resolved && panelError.about?.name && !liveSkillsFetching && !liveSkillsError
      ? liveSkills.some(s => s.name === panelError.about!.name)
        ? 'approved'
        : 'dismissed'
      : null
  // No top margin on the root, for the same reason as the tab's heading below:
  // this panel is the Skills tab's FIRST in-flow element whenever it renders,
  // and the pane already owns the gap under the tab strip. It is also WHY that
  // heading drops its margin outright instead of using `first:mt-0`: this panel
  // stays mounted even when it has no in-flow content.
  return (
    <div className="mb-2">
      {confirmDialog}
      {/* Suppressed when the ONLY thing to show is the resolved-candidate
          notice: a "Pending review (0)" heading over a sentence explaining
          there is nothing to review reads like a broken count. */}
      {pending.length > 0 && (
        <h4 className="text-sm font-semibold text-text-strong mb-2 flex items-center gap-2">
          {i18nT('pages.overview.skillsTab.pending_review_count', { count: pending.length })}
          <InfoTip text={i18nT('pages.overview.skillsTab.auto_generated_skill_candidates_awaiting_your_ap')} />
          <Btn danger className="ml-auto text-[11px]" onClick={async () => {
            if (dismissAll.isPending) return
            // Snapshot the queue so confirmation does not authorize later arrivals.
            const slugs = pending.map(p => p.slug)
            const ok = await confirm({
              title: i18nT('pages.overview.skillsTab.dismiss_all'),
              body: <p className="m-0" style={{ overflowWrap: 'anywhere' }}>{i18nT('pages.overview.skillsTab.dismiss_all_confirm', { count: slugs.length })}</p>,
              confirmLabel: i18nT('pages.overview.skillsTab.dismiss_all'),
            })
            if (ok) dismissAll.mutate(slugs)
          }}>{i18nT('pages.overview.skillsTab.dismiss_all')}</Btn>
        </h4>
      )}
      {pending.length > 0 && (
        <p className="text-[11px] text-muted mb-2">
          <Trans i18nKey="pages.overview.skillsTab.approval_required_hint" components={{ settingRef: <SettingRef configKey="skills.approval_required" /> }} />
        </p>
      )}
      {panelError && (
        <div className="mb-2">
          {/* ALWAYS ErrorNotice, whatever the framing: the value originates in
              a rejected mutation, and errors-use-error-notice (blocking)
              scopes by the value's origin — the shared surface is what keeps
              the journaled context and the Ask-agent hand-off attached. The
              achieved-outcome softening lives in the MESSAGE (catalog reason
              text), not in a parallel render path. The resolved outcome lives
              in the message too (panelOutcome above), so the banner states it
              exactly once. */}
          <ErrorNotice
            message={panelOutcome ? panelError.resolved![panelOutcome] : panelError.message}
            report={panelError.journal}
            askAgent
            /* Outcome-scoped hand-off: once the live list resolves what
               happened, nothing is broken — a link that still says
               "failure" is a false alarm for an achieved outcome. The
               surface stays ErrorNotice (the value's origin is a rejected
               mutation); only the label follows the resolved state. */
            askAgentLabel={
              panelOutcome
                ? i18nT('pages.overview.skillsTab.ask_agent_about_outcome')
                : i18nT('pages.overview.skillsTab.ask_agent_about_failure')
            }
            /* Dismissible: with the queue emptied nothing else ever evicts
               the notice, and a banner that cannot be closed outlives its
               usefulness for the whole session. */
            onDismiss={() => setPanelError(null)}
          />
        </div>
      )}
      {reviewMissing && (
        <div className="mb-2 text-[11px] p-2 rounded bg-bg-elevated border border-border text-muted">
          {i18nT('pages.overview.skillsTab.linked_candidate_no_longer_pending')}
        </div>
      )}
      {auditError && (
        /* A failed audit must not read as "no related skills": every row would
           otherwise render the empty relationship state. */
        <ErrorNotice
          className="mb-2"
          variant="inline"
          askAgent={askAgent}
          title={i18nT('pages.overview.skillsTab.audit_related_failed')}
          message={(auditError as Error).message}
          testId="skill-audit-related-failure"
        />
      )}
      {pending.length > 0 && (
        <Card>
          <div className="space-y-2">
            {shownPending.map(p => {
              const siblings = siblingUpdates(pending, p)
              return (
                <PendingCandidateRow
                  key={p.slug}
                  p={p}
                  autoOpen={p.slug === reviewSlug}
                  approveRefusal={approveRefusals[p.slug]}
                  approving={approvingSlugs.includes(p.slug)}
                  mixedQueue={pending.some(c => c.script_validation?.ok === false)}
                  olderUpdates={siblings.older}
                  hasNewer={siblings.hasNewer}
                  related={relatedBySlug.get(p.slug) ?? []}
                  onApprove={(slug, contentSha256, alsoDismiss) => {
                    // `approving` renders a tick after the click; the mutation
                    // cache holds the first approval at once, so a repeat in that
                    // tick sends nothing either.
                    if (qc.isMutating({ mutationKey: APPROVE_PENDING_KEY, predicate: m => (m.state.variables as { slug: string }).slug === slug })) return
                    approve.mutate({ slug, contentSha256, alsoDismiss })
                  }}
                  onDismiss={(s, contentSha256) => dismiss.mutate({ slug: s, contentSha256 })}
                  onOpenRelated={onOpenAudit}
                />
              )
            })}
          </div>
        </Card>
      )}
    </div>
  )
}
