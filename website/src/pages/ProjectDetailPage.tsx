import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { useIsMobile } from '../hooks/useIsMobile'
import { useReducedMotion } from '../hooks/useReducedMotion';
import { useNavigate } from 'react-router-dom';
import { Trans } from 'react-i18next';
import { AnimatePresence, motion } from 'framer-motion';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useAppDispatch, useAppStore } from '../store';
import { setPendingInput } from '../store/chatSlice';
import { loadDrafts, mergeIntoDraft } from '../utils/chatDrafts';
import type { CoordinatorApprovalTarget, ProjectRun, RunStatus } from '../types';
import DagView from './aidlc/DagView';
import PhasedView from './aidlc/PhasedView';
import TaskDetailPanel from './aidlc/TaskDetailPanel';
import { api } from '../api/client';
import { AlertTriangle, Download, Hourglass, Zap } from 'lucide-react';
import { Badge } from '../components/ui';
import ErrorNotice from '../components/ErrorNotice';
import StatusNotice from '../components/StatusNotice';
import { RadioChipGroup, radioChip } from '../components/RadioChipGroup';
import Tablist from '../components/Tablist';
import { isTerminalApprovalRefusal, noPendingApprovalError } from '../api/apiError';
import { coordinatorTarget } from '../types/approvalTarget';
import { useConfirm } from '../components/ConfirmDialog';
import { smartNotificationOn } from '../utils/smartNotification';
import { useGuardedLeave, usePublishNavigationStake, useRegisterNavigationLeaveGuard } from '../components/NavigationLeaveGuard';

import { i18nT } from '../i18n/t'
type Tab = 'idea' | 'tasks';
type ViewMode = 'dag' | 'phased';

/** Human text for a caught failure: the `ApiError` / `Error` message, else the value itself. */
const errText = (e: unknown): string => (e instanceof Error ? e.message : String(e));

/** Minimal shape of a step returned by api.updatePlan (subset of TaskDetail). */
interface SavedStep {
  index: number;
  title: string;
  description: string;
  depends_on: number[];
}

interface Props {
  run: ProjectRun;
  onRetry?: (index: number) => void;
  onRefresh?: () => void;
  /** Told whether task edits are typed but not saved, so the host asks before it opens another run. */
  onDirtyChange?: (dirty: boolean) => void;
  /** The step a link opened this run to answer. */
  stepToAnswer?: StepToAnswer | null;
}

/** A step the run is paused on, named by the link that leads to it. */
export interface StepToAnswer { taskId: string; index: number }

const tabCls = (active: boolean) =>
  `px-4 py-1.5 text-[13px] rounded cursor-pointer border transition-all ${active ? 'bg-accent text-accent-fg border-accent' : 'bg-transparent text-muted border-border hover:text-text hover:border-border-strong'}`;

/** A listed gate: its id, and the owner-bound target that decides it. */
interface ListedGate { id: string; target: CoordinatorApprovalTarget }
const NO_GATES: Record<number, ListedGate> = {};

interface RunDetailProps extends Props {
  tab: Tab;
  setTab: (tab: Tab) => void;
  view: ViewMode;
  setView: (view: ViewMode) => void;
}

/**
 * The page of one run, made anew for each run. Steps are known by their index, which
 * two runs share, so nothing kept for one run (the open editor's text, typed edits, a
 * save still on its way) may reach the other. The tab and layout the person chose stay.
 * With Smart notification off no note leads from one run to the other, and the page is
 * kept as before; the setting is read as the run changes, so a flip never drops typed edits.
 */
export default function ProjectDetailPage(props: Props) {
  const { task_id: id } = props.run;
  const [shown, setShown] = useState({ id, key: 0 });
  if (shown.id !== id) setShown({ id, key: shown.key + (smartNotificationOn() ? 1 : 0) });
  const [tab, setTab] = useState<Tab>('tasks');
  const [view, setView] = useState<ViewMode>('dag');
  return <RunDetail key={shown.key} {...props} tab={tab} setTab={setTab} view={view} setView={setView} />;
}

function RunDetail({ run, onRetry, onRefresh, onDirtyChange, stepToAnswer, tab, setTab, view, setView }: RunDetailProps) {
  const [selectedTask, setSelectedTask] = useState<number | null>(null);
  const [pendingEdits, setPendingEdits] = useState<Record<number, { title: string; description: string; depends_on: number[] }>>({});
  const [savedOverrides, setSavedOverrides] = useState<Record<number, { title: string; description: string; depends_on: number[] }>>({});
  useEffect(() => { setPendingEdits({}); setSavedOverrides({}); setSelectedTask(null); }, [run.task_id]);
  useEffect(() => { if (stepToAnswer) { setTab('tasks'); setSelectedTask(stepToAnswer.index); } }, [stepToAnswer, setTab]);
  const dispatch = useAppDispatch();
  const store = useAppStore();
  const navigate = useNavigate();

  const tasks = useMemo(() => (run.task_details || []).map(t => savedOverrides[t.index] ? { ...t, ...savedOverrides[t.index] } : t), [run.task_details, savedOverrides]);
  const idea = run.spec_content || run.original_input || '';
  const isMobile = useIsMobile()
  const selected = selectedTask !== null ? tasks.find(t => t.index === selectedTask) : null;

  // Poll pending approvals for force_approval gates
  // Each gate keeps the owner-bound target the listing sent with it (its
  // slot and server-issued instance), so a decide names the request this page
  // showed and never a later one that reused the gate's id. The listing is
  // global and up to three runs execute at once, each with its own task
  // indexes, so only a gate whose record names THIS run (`run_task_id`) is
  // mapped, keyed by the record's `task_index`; the id is opaque. The decide
  // is bound by the gate's instance, which names that record alone. A gate
  // that names no run belongs to no run this page can claim and is left out,
  // as is one listed without an instance, which names no request this page
  // could decide.
  const { data: listed, isError: approvalsFailed, error: approvalsError } = useQuery({
    queryKey: ['approvals', run.task_id],
    queryFn: async () => {
      const list = await api.approvals();
      const map: Record<number, ListedGate> = {};
      for (const a of list) {
        if (!a.run_task_id || a.run_task_id !== run.task_id || !Number.isInteger(a.task_index)) continue;
        const target = coordinatorTarget(a.id, a.slot, a.instance);
        if (!target) continue;
        map[a.task_index as number] = { id: a.id, target };
      }
      return { gates: map };
    },
    enabled: run.status === 'running',
    refetchInterval: 3000,
  });
  const gates = listed?.gates ?? NO_GATES;
  const approvalMap = useMemo(() => {
    const ids: Record<number, string> = {};
    for (const [index, gate] of Object.entries(gates)) ids[Number(index)] = gate.id;
    return ids;
  }, [gates]);
  // A press on a gate the listing no longer holds is refused here, the same
  // way every other surface refuses a press with no target, so it reaches
  // onDecideError and says the task is no longer waiting.
  const decideGate = (index: number, decision: 'approve' | 'reject') => {
    if (!Object.hasOwn(gates, index)) throw noPendingApprovalError();
    return api.decideApproval(gates[index].target, decision);
  };

  // The last approval decision / approval-flag toggle that failed. Both used
  // to vanish: the mutations had no onError and nothing read isError, so a
  // refused decision looked like one that had not been clicked.
  const [actionError, setActionError] = useState('');
  // A decide that found its gate gone: status, not an error.
  const [gateGone, setGateGone] = useState('');

  const queryClient = useQueryClient();
  // A refused decide renders through the page's own ErrorNotice. A terminal
  // refusal means the gate is gone, which is status: the notice names the
  // task whose gate was refused (another gate can still be waiting in the
  // banner below it), and the listing is refetched so the page drops its
  // Approve/Deny and its "waiting" banner.
  const onDecideError = (e: unknown, index: number | undefined) => {
    if (!isTerminalApprovalRefusal(e)) {
      setActionError(errText(e));
      return;
    }
    const task = index === undefined ? undefined : tasks.find(t => t.index === index);
    setGateGone(task
      ? i18nT('pages.projectDetailPage.task_approval_no_longer_pending', { index: task.index, title: task.title })
      : i18nT('components.approvalCard.approval_no_longer_pending'));
    queryClient.invalidateQueries({ queryKey: ['approvals', run.task_id] });
  };
  const { mutate: handleApprove } = useMutation({
    mutationFn: async (decision: 'approve' | 'reject') => {
      if (!selected) return;
      return decideGate(selected.index, decision);
    },
    onMutate: () => { setActionError(''); setGateGone(''); return { index: selected?.index }; },
    onSuccess: (_, decision) => {
      queryClient.invalidateQueries({ queryKey: ['approvals', run.task_id] });
      onRefresh?.();
      if (decision === 'reject' && selected) setSelectedTask(selected.index);
    },
    onError: (e, _decision, context) => onDecideError(e, context?.index),
  });
  const { mutate: dagApprove } = useMutation({
    mutationFn: async ({ index, decision }: { index: number; decision: 'approve' | 'reject' }) => {
      return decideGate(index, decision);
    },
    onMutate: () => { setActionError(''); setGateGone(''); },
    onSuccess: (_, { index, decision }) => {
      queryClient.invalidateQueries({ queryKey: ['approvals', run.task_id] });
      onRefresh?.();
      if (decision === 'reject') setSelectedTask(index);
    },
    onError: (e, { index }) => onDecideError(e, index),
  });
  const { mutateAsync: toggleApprovalMut } = useMutation({
    mutationFn: ({ index, updates }: { index: number; updates: Record<string, boolean> }) =>
      api.updateTask(run.task_id, index, updates),
    onMutate: () => setActionError(''),
    onSuccess: () => { onRefresh?.(); queryClient.invalidateQueries({ queryKey: ['approvals', run.task_id] }); },
    onError: (e) => setActionError(errText(e)),
  });
  const exportMutation = useMutation({
    mutationFn: () => api.exportPlanYaml(run.task_id),
    onError: (e) => {
      // eslint-disable-next-line no-console -- surface plan-export failures for debugging
      console.error('Failed to export plan YAML:', e);
    },
  });
  const handleToggleApproval = useCallback(async (index: number, field: 'requires_approval' | 'force_approval', value: boolean): Promise<boolean> => {
    try {
      const updates: Record<string, boolean> = { [field]: value };
      if (field === 'requires_approval' && !value) updates.force_approval = false;
      const res = await toggleApprovalMut({ index, updates });
      const ok = !!res?.ok || !('ok' in (res || {}));
      // A resolved `{ ok: false }` is a refusal too; the panel only reverts its
      // checkbox on `false`, so the reason has to be shown from here.
      if (!ok) setActionError(res?.error || i18nT('pages.projectDetailPage.failed_to_update_task'));
      return ok;
    } catch { return false; }  // onError above already recorded the message
  }, [toggleApprovalMut]);
  const isPlanning = run.status === 'planning';
  const editableStatuses: RunStatus[] = ['planned', 'failed', 'cancelled', 'running', 'paused'];
  const editable = editableStatuses.includes(run.status);
  const pendingEditIds = useMemo(() => new Set(Object.keys(pendingEdits)), [pendingEdits]);
  // Typed task edits live only in this page's state until Save, so every exit
  // that would drop them asks first: a route change through the shell's leave
  // guard, a reload or tab close through `beforeunload`, and a run switch in the
  // host through `onDirtyChange`.
  const editsDirty = pendingEditIds.size > 0;
  const { confirm, confirmDialog } = useConfirm();
  useRegisterNavigationLeaveGuard(() => {
    if (!editsDirty) return true;
    void confirm({
      title: i18nT('pages.artifactDetailPage.discard_unsaved_changes'),
      confirmLabel: i18nT('pages.artifactDetailPage.discard_changes_button'),
    // The open panel keeps its own copy of the draft, so it closes too: reopened,
    // it reads the task as saved.
    }).then(ok => { if (ok) { setPendingEdits({}); setSelectedTask(null); } });
    return false;
  });
  usePublishNavigationStake(editsDirty);
  const guardedLeave = useGuardedLeave();
  useEffect(() => {
    onDirtyChange?.(editsDirty);
    return () => onDirtyChange?.(false);
  }, [editsDirty, onDirtyChange]);
  useEffect(() => {
    if (!editsDirty) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ''; };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [editsDirty]);
  const pendingEditIndexes = useMemo(() => new Set(Object.keys(pendingEdits).map(Number)), [pendingEdits]);

  const handleEdit = useCallback((index: number, updates?: { title: string; description: string; depends_on: number[] }) => {
    setPendingEdits(prev => {
      if (!updates) { const { [index]: _, ...rest } = prev; return rest; }
      return { ...prev, [index]: updates };
    });
  }, []);

  const savedOverridesRef = useRef(savedOverrides);
  savedOverridesRef.current = savedOverrides;

  const { mutateAsync: updateSingleTask } = useMutation({
    mutationFn: ({ index, updates }: { index: number; updates: { title: string; description: string; depends_on: number[] } }) =>
      api.updateTask(run.task_id, index, updates),
    onSuccess: (res, { index }) => {
      const override = { title: res.title, description: res.description, depends_on: res.depends_on };
      setSavedOverrides(prev => ({ ...prev, [index]: override }));
      setPendingEdits(prev => { const next = { ...prev }; delete next[index]; return next; });
    },
  });
  const handleSaveTask = useCallback(async (index: number, updates: { title: string; description: string; depends_on: number[] }) => {
    // For active runs (running/paused), use single-task update endpoint
    if (run.status === 'running' || run.status === 'paused') {
      const res = await updateSingleTask({ index, updates });
      return { title: res.title, description: res.description, depends_on: res.depends_on };
    }
    // For stopped runs (planned/failed/cancelled), use full plan update
    const currentOverrides = savedOverridesRef.current;
    const updatedSteps = (run.task_details || []).map(t =>
      currentOverrides[t.index] ? { ...t, ...currentOverrides[t.index] } : t
    ).map(t => t.index === index ? { ...t, ...updates } : t);
    try {
      const res = await api.updatePlan(run.task_id, updatedSteps.map(t => ({
        title: t.title, description: t.description, depends_on: t.depends_on, requires_approval: t.requires_approval,
      })));
      const savedSteps: SavedStep[] = res.steps || [];
      const saved = savedSteps.find((s) => s.index === index);
      const override = saved ? { title: saved.title, description: saved.description, depends_on: saved.depends_on } : updates;
      setSavedOverrides(prev => ({ ...prev, [index]: override }));
      setPendingEdits(prev => { const next = { ...prev }; delete next[index]; return next; });
      return override;
    } catch (e) {
      // eslint-disable-next-line no-console -- surface plan-update failures for debugging
      console.error('Failed to update plan:', e);
      throw e;
    }
  }, [run.task_details, run.task_id, run.status, updateSingleTask]);

  return (
    <div className="flex flex-1 min-h-0 overflow-hidden">
      {confirmDialog}
      {/* The panel owns the pane while narrow, so the task view steps aside.
          Hidden rather than unmounted: the view holds scroll position and the
          DAG's own layout, and rotating a phone crosses the breakpoint. */}
      <div className={`flex-1 min-w-0 flex flex-col min-h-0 ${isMobile && selected ? 'hidden' : ''}`}>
        {/* Tab bar */}
        <div className="pl-rail-offset-4 pr-rail-offset-4 py-2 border-b border-border flex gap-1 items-center shrink-0">
          {/* Idea / Tasks switches the content below, so it is a tablist with
              the open tab marked selected (#32055). One shared subtree, not a
              panel per tab, which is the case Tablist is for. */}
          <Tablist<Tab>
            tabs={[
              { key: 'idea', label: i18nT('pages.projectDetailPage.idea') },
              { key: 'tasks', label: i18nT('pages.projectDetailPage.tasks') },
            ]}
            value={tab}
            onChange={setTab}
            ariaLabel={i18nT('pages.projectDetailPage.view_label')}
            layoutId="project-detail-tab-indicator"
          />
          {tab === 'tasks' && !isPlanning && (
            <>
              <span className="mx-1 text-muted">·</span>
              {/* One-of-two layout of the same task list: a radio group, so the
                  chosen layout is announced and not shown by colour alone. */}
              <RadioChipGroup className="flex gap-1 items-center" ariaLabel={i18nT('pages.projectDetailPage.layout_label')}>
                <button type="button" {...radioChip(view === 'dag')} onClick={() => setView('dag')} className={tabCls(view === 'dag')}>{i18nT('pages.projectDetailPage.dag')}</button>
                <button type="button" {...radioChip(view === 'phased')} onClick={() => setView('phased')} className={tabCls(view === 'phased')}>{i18nT('pages.projectDetailPage.phased')}</button>
              </RadioChipGroup>
            </>
          )}
          <div className="flex-1" />
          {/* Auto-approve indicator — mirrors the badge on the ProjectsPage
              rail card. Placed before Export YAML so it sits with the row's
              secondary actions. Live-grant gated so a paused run whose grant
              expired doesn't assert active trust (matches ProjectsPage.tsx's
              sync effect). Uses the shared `Badge` primitive (variant='warn'
              = amber pill) per GPT 5.6 Round 4 review (2026-08-19). The
              detail-header row has more horizontal room than the 220px rail
              card, so we keep the visible "Auto-approve" text above the
              `sm` viewport breakpoint (per Fable UX 2026-08-18); below `sm`
              (640px) — a narrow phone viewport or a heavily localized
              locale — the text collapses to icon-only so the row cannot
              overflow (per GPT 5.6 Round 3 2026-08-19). The `aria-label`
              carries the accessible name in every state. */}
          {(run.auto_approve_remaining_secs ?? 0) > 0 && (
            <Badge
              variant="warn"
              role="img"
              className="shrink-0 mr-2"
              aria-label={i18nT('pages.projectsPage.auto_approve_tool_calls')}
              title={i18nT('pages.projectsPage.auto_approve_tool_calls')}
              data-testid="auto-approve-badge"
            >
              <Zap className="lucide-inline" />
              <span className="hidden sm:inline">
                {i18nT('pages.projectsPage.auto_approve')}
              </span>
            </Badge>
          )}
          {!isPlanning && (run.task_details || []).length > 0 && (
            /* `aria-disabled` plus the guard, NOT `disabled`, which leaves the tab
               order and drops a keyboard user's focus to the page while it runs. */
            <button
              onClick={() => { if (!exportMutation.isPending) exportMutation.mutate() }}
              aria-disabled={exportMutation.isPending || undefined}
              title={i18nT('pages.projectDetailPage.export_this_plan_as_a_yaml_workflow_re_importabl')}
              className={`flex items-center gap-1.5 px-3 py-1.5 text-[13px] rounded border border-border text-muted cursor-pointer transition-all hover:text-accent hover:border-accent ${exportMutation.isPending ? 'opacity-50 cursor-not-allowed' : ''}`}
            >
              <Download size={13} /> {exportMutation.isPending ? i18nT('pages.projectDetailPage.exporting') : i18nT('pages.projectDetailPage.export_yaml')}
            </button>
          )}
        </div>

        {/* No hand-off: `pendingEdits` (task title / description / depends_on
            drafts, kept in this page's state and shown as the DAG's pending
            badge) and the open TaskDetailPanel's edit form are unsaved local
            state; the parent ProjectsPage also holds an unsaved `workspaceDir`
            override. A hand-off unmounts all of it. */}
        <ErrorNotice message={run.status === 'failed' ? run.error : ''} className="mx-4 mt-2 shrink-0" testId="project-detail-run-error" />
        <ErrorNotice message={approvalsFailed ? errText(approvalsError) : ''} className="mx-4 mt-2 shrink-0" testId="project-detail-approvals-error" />
        <ErrorNotice message={actionError} onDismiss={() => setActionError('')} className="mx-4 mt-2 shrink-0" testId="project-detail-action-error" />
        <StatusNotice tone="info" message={gateGone} onDismiss={() => setGateGone('')} className="mx-4 mt-2 shrink-0" testId="project-detail-gate-gone" />
        <ErrorNotice message={exportMutation.isError ? errText(exportMutation.error) : ''} onDismiss={() => exportMutation.reset()} className="mx-4 mt-2 shrink-0" testId="project-detail-export-error" />

        {/* Approval banner */}
        {run.status === 'running' && Object.keys(approvalMap).length > 0 && (() => {
          const tasks = run.task_details || [];
          const pendingTasks = Object.keys(approvalMap).map(Number).map(idx => tasks.find(t => t.index === idx)).filter(t => t && t.status === 'in_progress');
          if (!pendingTasks.length) return null;
          const t = pendingTasks[0]!;
          return (
            <div className="mx-4 mt-2 px-4 py-2.5 bg-[#eab308]/10 border border-[#eab308]/40 rounded-md flex items-center gap-3 text-[13px] shrink-0">
              <span className="text-[#eab308]"><AlertTriangle size={16} /></span>
              <span className="text-[#eab308]/90 flex-1"><Trans i18nKey="pages.projectDetailPage.approval_required_task_waiting" values={{ index: t.index }} components={{ strong: <strong />, title: <>{t.title}</> }} /></span>
              <button onClick={() => setSelectedTask(t.index)} className="px-3 py-1 bg-[#eab308] hover:bg-[#ca8a04] text-black text-[13px] rounded font-medium cursor-pointer border-none transition-all">{i18nT('pages.projectDetailPage.go_to_task')}</button>
            </div>
          );
        })()}
        {/* Content */}
        <div className="flex-1 min-h-0 min-w-0 overflow-auto p-4">
          {isPlanning ? (
            <PlanningOverlay />
          ) : tab === 'idea' ? (
            idea ? (
              <div>
                <div className="whitespace-pre-wrap text-[13px] text-muted bg-bg-elevated rounded-lg p-4 max-h-[500px] overflow-auto border border-border">{idea}</div>
                {/* The seed replaces the open chat's draft, so the idea is joined to its unsent text. */}
                <button onClick={() => guardedLeave(() => {
                  const slot = store.getState().chat.activeSlot
                  dispatch(setPendingInput(slot ? mergeIntoDraft(loadDrafts()[slot], idea) : idea))
                  navigate('/chat?prefill=plan')
                })}
                  className="mt-3 px-4 py-1.5 text-[13px] rounded-md bg-accent text-accent-fg border-none cursor-pointer hover:bg-accent-hover transition-all">
                  {i18nT('pages.projectDetailPage.edit_in_chat')}
                </button>
              </div>
            ) : (
              <div className="text-muted text-[13px]">{i18nT('pages.projectDetailPage.no_idea_or_spec_content_available')}</div>
            )
          ) : view === 'dag' ? (
            <DagView
              nodes={tasks.map(t => ({ id: String(t.index), title: t.title, status: t.status, task_type: t.task_type, requires_approval: t.requires_approval }))}
              edges={tasks.flatMap(t => (t.depends_on || []).map((d: number) => ({ from: String(d), to: String(t.index) })))}
              onNodeClick={(id) => setSelectedTask(Number(id))}
              selectedId={selectedTask !== null ? String(selectedTask) : undefined}
              pendingEditIds={pendingEditIds}
              approvalMap={run.status === 'running' ? approvalMap : undefined}
              onApprove={(index, decision) => dagApprove({ index, decision })}
            />
          ) : (
            <PhasedView tasks={tasks} onTaskClick={setSelectedTask} selectedIndex={selectedTask} pendingEditIndexes={pendingEditIndexes} />
          )}
        </div>
      </div>

      <AnimatePresence>
        {selected && (
          <motion.div
            key="task-panel"
            initial={{ width: 0, opacity: 0 }}
            animate={{ width: isMobile ? '100%' : 'auto', opacity: 1 }}
            exit={{ width: 0, opacity: 0 }}
            transition={{ duration: 0.15, ease: [0.16, 1, 0.3, 1] }}
            // This wrapper is the other half of the fix. `width: 'auto'` with
            // `shrink-0` is a box that hugs its content, so the panel's own
            // full-width class would resolve against a 42px box at a 390px row.
            className={`overflow-hidden h-full ${isMobile ? 'flex-1 min-w-0' : 'shrink-0'}`}
          >
            <TaskDetailPanel task={selected} allTasks={tasks} onClose={() => setSelectedTask(null)} onRetry={onRetry} onApprove={approvalMap[selected.index] ? handleApprove : undefined} onToggleApproval={editable ? handleToggleApproval : undefined} editable={editable && ((run.status === 'running' || run.status === 'paused') ? selected.status === 'pending' : true)} onSave={handleSaveTask} pendingEdits={pendingEdits} onEdit={handleEdit} answer={stepToAnswer?.index === selected.index ? stepToAnswer : null} />
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

function PlanningOverlay() {
  const [dots, setDots] = useState('');
  // Ticking text is motion too: under reduced motion the line holds still,
  // and the static copy below it still says the plan is being built.
  const reduceMotion = useReducedMotion();
  useEffect(() => {
    if (reduceMotion) return;
    const iv = setInterval(() => setDots(d => d.length >= 3 ? '' : d + '.'), 500);
    return () => clearInterval(iv);
  }, [reduceMotion]);
  return (
    <div className="flex items-center justify-center h-full">
      <div className="text-center">
        {/* Static glyph plus a shimmer bar — the ticking dots and the sweep carry
            the "work in flight" signal, so nothing here spins. */}
        <Hourglass size={28} className="text-accent mx-auto mb-4" />
        <div className="text-accent text-[16px] font-semibold">{i18nT('pages.projectDetailPage.generating_execution_plan')}{reduceMotion ? '' : dots}</div>
        <div className="text-muted text-[13px] mt-1">{i18nT('pages.projectDetailPage.analyzing_task_and_building_step_by_step_plan')}</div>
        <div className="skeleton h-1.5 w-40 rounded-full mx-auto mt-4" aria-hidden="true" />
        <div className="text-muted text-[12px] mt-3">{i18nT('pages.projectDetailPage.the_dag_view_will_appear_once_the_plan_is_ready')}</div>
      </div>
    </div>
  );
}
