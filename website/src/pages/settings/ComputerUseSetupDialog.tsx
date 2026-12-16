import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, CircleAlert, ExternalLink, LoaderCircle } from 'lucide-react'
import { Dialog, DialogBody, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '../../components/ui/dialog'
import { Btn } from '../../components/ui'
import AgentSpecNotRewrittenNotice, { agentSpecNotRewritten } from '../../components/AgentSpecNotRewrittenNotice'
import ErrorNotice from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'
import RestartButton from '../../components/RestartButton'
import { api, ApiError } from '../../api/client'
import type { ComputerUseConfigData, ComputerUseSetupAction, ComputerUseSetupDoc, ComputerUseSetupStep } from '../../api/client'
import type { ComputerUseSessionCause } from '../../api/client/browserAndComputerUse'
import { withReason } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { COMPUTER_USE_SETUP_QK, useComputerUseSetupAction, useComputerUseSetupQuery } from '../../hooks/useComputerUseSetup'
import { useRestartRefusal } from '../../hooks/useRestartRefusal'
import { useAppSelector } from '../../store'
import { WorkConfirmDeclined } from '../../utils/workInFlight'
import { RestartGatewayButton } from './AboutPanelUpdateFlow'
import {
  sessionKindKey,
  setupPollInterval,
  stepLabelKey,
  stepsFor,
  viewFor,
  waitExpired,
  waitingState,
  blockedKey,
  checkFailedKey,
  grantPollInterval,
  grantStep,
  openScreenRecordingWatch,
  openSystemSettings,
  permissionStep,
  privateDesktopStarting,
  problemText,
  retriesCheck,
  sawScreenRecordingTurnOn,
  watchScreenRecording,
  SETUP_INSTALL_POLL_MAX_MS,
  SETUP_POLL_MAX_MS,
  STEP_ACTION_LABEL,
  type PermissionAction,
  type SetupPane,
  type SetupView,
} from './computerUseSetup'
import { GrantAnswerLine, useAccessibilityAsk } from './ComputerUseSetupStatus'

const CONFIG_QK = ['computer-use-config']

/** Catalog keys for the screen-reader status of each step. Literal keys so the
 *  i18n key checker resolves them. */
const STEP_STATUS_KEY: Record<ComputerUseSetupStep['status'], string> = {
  done: 'pages.settings.computerUseSetup.step_status_done',
  current: 'pages.settings.computerUseSetup.step_status_current',
  pending: 'pages.settings.computerUseSetup.step_status_pending',
  failed: 'pages.settings.computerUseSetup.step_status_failed',
  not_applicable: 'pages.settings.computerUseSetup.step_status_not_applicable',
}

/** The no-desktop body on a Mac, one per refusal cause. Literal keys so the i18n
 *  key checker resolves them. */
const MAC_NO_DESKTOP_BODY: Record<ComputerUseSessionCause, string> = {
  nobody_signed_in: 'pages.settings.computerUseSetup.no_desktop_body_macos_nobody_signed_in',
  other_user_at_console: 'pages.settings.computerUseSetup.no_desktop_body_macos_other_user_at_console',
  outside_window_server: 'pages.settings.computerUseSetup.no_desktop_body_macos_outside_window_server',
}

/** The progress rail: one row per step, the current one marked for assistive
 *  technology with `aria-current="step"`. */
function StepRail({ doc }: { doc: ComputerUseSetupDoc }) {
  const steps = stepsFor(doc).filter(s => s.status !== 'not_applicable')
  return (
    <ol aria-label={i18nT('pages.settings.computerUseSetup.progress_label')} className="m-0 flex list-none flex-wrap gap-x-4 gap-y-1 p-0" data-testid="cu-setup-steps">
      {steps.map(step => {
        const tone =
          step.status === 'done' ? 'text-ok-text' : step.status === 'current' ? 'text-text-strong font-semibold' : step.status === 'failed' ? 'text-danger-text' : 'text-muted'
        return (
          <li key={step.id} aria-current={step.status === 'current' ? 'step' : undefined} className={`inline-flex items-center gap-1 text-[12px] ${tone}`} data-step={step.id} data-status={step.status}>
            {step.status === 'done' ? <Check size={12} aria-hidden="true" /> : step.status === 'failed' ? <CircleAlert size={12} aria-hidden="true" /> : <span aria-hidden="true">•</span>}
            <span>{i18nT(stepLabelKey(step.id))}</span>
            <span className="sr-only">{i18nT(STEP_STATUS_KEY[step.status] ?? STEP_STATUS_KEY.pending)}</span>
          </li>
        )
      })}
    </ol>
  )
}

function Spinner() {
  return <LoaderCircle size={14} aria-hidden="true" className="animate-spin motion-reduce:animate-none" />
}

/** The heading for each of the private desktop's problems. Literal keys so the
 *  i18n key checker resolves every one. */
const PRIVATE_PROBLEM_TITLE_KEY: Record<string, string> = {
  private_desktop_missing: 'pages.settings.computerUsePrivateDesktop.missing_title',
  private_desktop_unavailable: 'pages.settings.computerUsePrivateDesktop.unavailable_title',
  private_desktop_failed: 'pages.settings.computerUsePrivateDesktop.failed_title',
  // Its reason leads with its step (Start again), so its title is the failed start's.
  private_desktop_crash_loop: 'pages.settings.computerUsePrivateDesktop.failed_title',
  private_desktop_stuck: 'pages.settings.computerUsePrivateDesktop.stuck_title',
}

/** The restart a stuck private desktop's text names: the same `POST /api/restart`
 *  and two-step button the About tab uses. A failure goes to the dialog's own error
 *  line through `onError`, which an empty string clears. */
function RestartGatewayAction({ onError }: { onError: (message: string) => void }) {
  const [restarting, setRestarting] = useState(false)
  const failed = i18nT('pages.settings.aboutPanel.restart_failed')
  const restartRefusal = useRestartRefusal(detail => {
    setRestarting(false)
    onError(detail || failed)
  })
  const restart = useMutation({
    mutationFn: () => api.restartGateway(),
    onMutate: () => { onError(''); restartRefusal.begin() },
    onSuccess: () => setRestarting(true),
    onError: (e: unknown) => {
      restartRefusal.end()
      // Declining the "work is running" confirmation is a quiet cancel.
      if (!(e instanceof WorkConfirmDeclined)) onError(e instanceof ApiError && e.message ? e.message : failed)
    },
  })
  return (
    <RestartGatewayButton
      primary
      label={i18nT('pages.settings.computerUsePrivateDesktop.stuck_title')}
      pending={restart.isPending}
      restarting={restarting}
      onConfirm={() => restart.mutate()}
      testId="cu-private-restart"
    />
  )
}

interface PrivateDesktopViewProps {
  doc: ComputerUseSetupDoc
  /** The problem's text (`problemText`), or null. */
  problem: string | null
  busy: boolean
  /** The setup action in flight, if any. */
  pending?: ComputerUseSetupAction
  run: (action: ComputerUseSetupAction) => void
  close: () => void
  checkAgainBtn: ReactNode
  /** Shows a restart's failure on the dialog's error line; an empty string clears it. */
  onActionError: (message: string) => void
  /** Reads the setup document again. */
  reread: () => void
}

/** The view while the private desktop of a Linux gateway with no desktop session
 *  decides the document: Start, or why it cannot run. Of the setup actions it posts
 *  only Start; the document that answers it, and each read while it starts, is what
 *  shows next. */
function privateDesktopView({ doc, problem, busy, pending, run, close, checkAgainBtn, onActionError, reread }: PrivateDesktopViewProps): {
  title: string
  /** What the title names, for the tip beside it; none when the title says enough. */
  hint?: string
  body: ReactNode
  actions: ReactNode
} {
  const code = doc.problem?.code ?? ''
  const on = doc.private_desktop !== undefined && doc.private_desktop.state !== 'off'
  // A refusal that waits on a restart, which its reason asks for, offers that restart
  // first and as the one primary, since Start is refused again until it ran: the chat
  // sessions' (Settings › Connections' Apply & Restart, after which the document is read
  // again), or Kiro Crew's, as for a stuck desktop.
  const restart = code === 'private_desktop_failed' ? doc.private_desktop?.restart : ''
  const restarts = restart === 'sessions' || restart === 'gateway'
  // A start that runs is only waited on: a second Start would ask for the same start.
  const startBtn = privateDesktopStarting(doc) ? checkAgainBtn : (
    <Btn type="button" primary={!restarts} onClick={() => run('start_private_desktop')} disabled={busy} busy={pending === 'start_private_desktop'} data-testid="cu-private-start">
      {i18nT('pages.settings.computerUsePrivateDesktop.start_action')}
    </Btn>
  )
  if (!code) {
    // What the owner must read before Start is its consequence: who reaches it, what
    // its apps can use, and until when, which names the way back: the switch, and where
    // it is. What it is sits in the title's tip.
    return {
      title: i18nT('pages.settings.computerUsePrivateDesktop.offer_title'),
      hint: i18nT('pages.settings.computerUsePrivateDesktop.offer_what'),
      body: (
        <p className="m-0" data-testid="cu-private-risk">
          {i18nT('pages.settings.computerUsePrivateDesktop.offer_risk')}
        </p>
      ),
      actions: startBtn,
    }
  }
  let actions: ReactNode = checkAgainBtn
  if (code === 'private_desktop_unavailable') {
    actions = (
      <Btn type="button" onClick={close}>
        {i18nT('pages.settings.computerUseSetup.close')}
      </Btn>
    )
  } else if (code === 'private_desktop_crash_loop' || (code === 'private_desktop_failed' && on)) {
    // A desktop that stopped stays stopped until Start, which checks the host again
    // itself, so a read could only show the same view.
    actions = startBtn
  } else if (code === 'private_desktop_stuck') {
    // It clears once the programs it could not stop end, which Check again reads, or
    // with the restart its text names.
    actions = (
      <>
        <RestartGatewayAction onError={onActionError} />
        {checkAgainBtn}
      </>
    )
  }
  if (restarts) {
    actions = (
      <>
        {restart === 'sessions' ? <RestartButton onRestarted={reread} /> : <RestartGatewayAction onError={onActionError} />}
        {actions}
      </>
    )
  }
  // The problem names the missing programs; the block's command installs them.
  const install = code === 'private_desktop_missing' ? doc.private_desktop?.install_hint : ''
  const shown = problem || doc.problem?.message || null
  // A Linux too old is that one line alone: what is too old stays in the document's
  // reason and next step, for support, and gets no tip here.
  return {
    title: i18nT(PRIVATE_PROBLEM_TITLE_KEY[code] ?? PRIVATE_PROBLEM_TITLE_KEY.private_desktop_failed),
    body: (
      <>
        <ErrorNotice askAgent message={shown} />
        {install && (
          <p className="m-0" data-testid="cu-private-install">
            {install}
          </p>
        )}
      </>
    ),
    actions,
  }
}

export interface ComputerUseSetupDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** The config snapshot, for the intro's enable and its policy lock. */
  config?: ComputerUseConfigData
}

/**
 * The first-use Computer Use setup dialog.
 *
 * Progressive and resumable: each view answers the setup document's current
 * state, and the progress lives on the server, so closing the dialog at any
 * point loses nothing and reopening it lands on the same step.
 *
 * Two rules this component keeps, each pinned by a test:
 *  - every wait is bounded. A moving state (installing, validating, or the
 *    private desktop starting or stuck) polls for a fixed time, then says it is
 *    taking longer than expected and offers Check again. No spinner runs forever;
 *  - "ready" is shown only when the document says `ready`.
 */
export function ComputerUseSetupDialog({ open, onOpenChange, config }: ComputerUseSetupDialogProps) {
  const qc = useQueryClient()
  // When the current wait began. Reset on every state change and on each user
  // action, so Check again starts a fresh bounded window.
  const [since, setSince] = useState(() => Date.now())
  const [now, setNow] = useState(() => Date.now())
  const [actionError, setActionError] = useState('')
  const [sessionsRestarted, setSessionsRestarted] = useState(false)
  // The enable saved, but the agent spec was not rebuilt to carry the tools.
  const [specNotRewritten, setSpecNotRewritten] = useState(false)
  const sinceRef = useRef(since)
  sinceRef.current = since

  const setupQ = useComputerUseSetupQuery({
    enabled: open,
    refetchInterval: doc => setupPollInterval(waitingState(doc), sinceRef.current, Date.now()),
  })
  const actionMut = useComputerUseSetupAction()
  const enableMut = useMutation({
    mutationFn: () => api.saveComputerUseConfig({ enabled: true }),
    onSuccess: data => {
      qc.setQueryData(CONFIG_QK, data)
      if ((data?.sessions_reset ?? 0) > 0) setSessionsRestarted(true)
      if (data && 'agent_spec_rewritten' in data) setSpecNotRewritten(agentSpecNotRewritten(data))
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: CONFIG_QK })
      void qc.invalidateQueries({ queryKey: COMPUTER_USE_SETUP_QK })
    },
  })

  const doc = setupQ.data

  // The macOS grants: the panel's config query, seeded from its payload and never
  // fetched on open. While a grant is missing the dialog re-reads it at the card's
  // cadence, bounded from its last click, so a switch turned on in System Settings
  // moves it on even after the card's own poll stopped.
  const [grantSince, setGrantSince] = useState(() => Date.now())
  const cfgQ = useQuery<ComputerUseConfigData>({
    queryKey: CONFIG_QK,
    queryFn: api.getComputerUseConfig,
    enabled: open && config !== undefined,
    initialData: config,
    staleTime: Infinity,
    refetchInterval: q => grantPollInterval(doc ? grantStep(doc, q.state.data?.permissions) : null, grantSince, Date.now()),
  })
  const permissions = cfgQ.data?.permissions ?? config?.permissions
  // Screen Recording read missing and then granted under one gateway: macOS
  // applies it only once the app has quit and opened again. A new gateway start
  // time in the status push means Kiro Crew started again, which ends that wait,
  // and a reading that arrived before it, cached or handed out again, cannot start
  // it over (`watchScreenRecording`). Derived during render, so the reading that
  // turns it on never shows the check first.
  const gatewayStart = useAppSelector(s => s.dashboard.status?.start_time)
  const [srWatch, setSrWatch] = useState(() => openScreenRecordingWatch(gatewayStart))
  const watched = watchScreenRecording(srWatch, gatewayStart, permissions, cfgQ.dataUpdatedAt)
  if (watched !== srWatch) setSrWatch(watched)
  const screenRecordingTurnedOn = sawScreenRecordingTurnOn(watched, permissions)
  const step = doc ? grantStep(doc, permissions, screenRecordingTurnedOn) : null
  // A new permission step is a new wait.
  useEffect(() => setGrantSince(Date.now()), [step])
  const grantAsk = useAccessibilityAsk(() => setGrantSince(Date.now()))
  // The step's title, line, hint and buttons, from one table.
  const permission = step ? permissionStep(step, permissions?.responsible, grantAsk.offered) : null

  const blockedTextKey = doc ? blockedKey(doc) : null
  const blockedMessage = blockedTextKey ? i18nT(blockedTextKey, { how: doc?.blocked ?? '' }) : null
  const checkFailedTextKey = doc ? checkFailedKey(doc) : null
  const problem = doc ? problemText(doc, blockedMessage, checkFailedTextKey ? i18nT(checkFailedTextKey) : null) : null
  /** True when the view's own body already shows `problem`, so it is not repeated. */
  let bodyShowsProblem = false
  const state = doc?.state
  const privateState = doc?.private_desktop?.state
  // The private desktop starting or stuck moves on its own too (`waitingState`).
  const wait = waitingState(doc)
  // A check started while a grant step shows (the card's Run check included) shows
  // the check's own view while it runs: its Allow line and progress. Its answer then
  // picks the view again. A step that asks for a restart keeps its heading.
  const checking = actionMut.isPending && actionMut.variables === 'verify'
  const docView: SetupView | undefined = doc ? viewFor(doc, permissions, screenRecordingTurnedOn) : undefined
  const view: SetupView | undefined = docView === 'permission' && permission?.need === 'grant' && checking ? 'verify' : docView

  // A new state, the document's or the private desktop's, is a new wait.
  const lastState = useRef<string | undefined>(undefined)
  const stateKey = state === undefined ? undefined : `${state}/${privateState ?? ''}`
  useEffect(() => {
    if (stateKey === lastState.current) return
    lastState.current = stateKey
    const t = Date.now()
    setSince(t)
    setNow(t)
  }, [stateKey])

  // Re-render once the current wait's bound passes, so a spinner turns into
  // "taking longer than expected" even though the poll has stopped.
  useEffect(() => {
    if (!open || !wait) return
    const bound = wait === 'installing' ? SETUP_INSTALL_POLL_MAX_MS : SETUP_POLL_MAX_MS
    const left = since + bound - Date.now()
    if (left <= 0) return
    const timer = window.setTimeout(() => setNow(Date.now()), left + 50)
    return () => window.clearTimeout(timer)
  }, [open, wait, since])

  // Move focus to the view's heading when the view changes, so a keyboard or
  // screen-reader user lands on the new step instead of a button that vanished.
  // A new permission step is a new heading too.
  const headingRef = useRef<HTMLHeadingElement>(null)
  const lastView = useRef<string | undefined>(undefined)
  const viewKey = view === 'permission' ? `permission:${step}` : view
  useEffect(() => {
    if (!open) {
      lastView.current = undefined
      return
    }
    if (viewKey && lastView.current && viewKey !== lastView.current) headingRef.current?.focus()
    lastView.current = viewKey
  }, [open, viewKey])

  const busy = actionMut.isPending || enableMut.isPending
  const expired = waitExpired(wait, since, now)
  // Only the reads a Check again click started: a poll or a focus read is no
  // action of the button's, so it never shows busy for one.
  const [reading, setReading] = useState(false)
  const readAgain = (...reads: Array<Promise<unknown>>) => {
    setReading(true)
    void Promise.allSettled(reads).then(() => setReading(false))
  }

  const run = (action: ComputerUseSetupAction) => {
    setActionError('')
    const t = Date.now()
    setSince(t)
    setNow(t)
    actionMut.mutate(action, {
      onError: () => setActionError(i18nT('pages.settings.computerUseSetup.action_failed')),
      // Switching driver changes what the Settings page reports as supported.
      onSuccess: () => {
        if (action === 'use_builtin_driver') void qc.invalidateQueries({ queryKey: CONFIG_QK })
      },
    })
  }
  // A desktop check that did not pass is cleared only by a new check, so on a held
  // document that says so the button runs one, and is named for it.
  const rerunsCheck = !setupQ.isError && doc !== undefined && retriesCheck(doc)
  const checkAgain = () => {
    if (rerunsCheck) {
      run('verify')
      return
    }
    // Every read re-detects the session and the driver, so Check again is a read.
    setActionError('')
    const t = Date.now()
    setSince(t)
    setNow(t)
    readAgain(setupQ.refetch())
  }
  // Run check on a grant step: the readings are advisory, so the check itself says
  // whether the grants work. The grants are read again beside it.
  const runCheckFromGrant = () => {
    setGrantSince(Date.now())
    void cfgQ.refetch()
    run('verify')
  }
  const enable = () => {
    setActionError('')
    enableMut.mutate(undefined, {
      onError: () => setActionError(i18nT('pages.settings.computerUseSetup.action_failed')),
    })
  }
  const close = () => onOpenChange(false)

  /** The open-source driver was chosen on a Mac, where it is not offered. */
  const macosUpstream = doc?.platform === 'macos' && doc.driver.kind === 'upstream'

  // The upstream driver was blocked at launch: offer the built-in driver as the way
  // forward (the error text names it).
  const builtinBtn =
    blockedMessage ? (
      <Btn type="button" primary onClick={() => run('use_builtin_driver')} disabled={busy} busy={actionMut.isPending && actionMut.variables === 'use_builtin_driver'} data-testid="cu-use-builtin">
        {i18nT('pages.settings.computerUseSetup.use_builtin_action')}
      </Btn>
    ) : null
  const checkAgainBtn = (
    <Btn type="button" onClick={checkAgain} disabled={busy} busy={reading || (actionMut.isPending && actionMut.variables === 'verify')}>
      {i18nT(rerunsCheck ? 'pages.settings.computerUseSetup.verify_action' : 'pages.settings.computerUseSetup.check_again')}
    </Btn>
  )

  let title = ''
  /** An InfoTip beside the heading, for a description the step needs once. */
  let hint: string | null = null
  let body: ReactNode = null
  let actions: ReactNode = null

  const waitingLine = (text: string) => (
    <p className="m-0 inline-flex items-center gap-2 text-[13px] text-muted" role="status">
      <Spinner />
      {text}
    </p>
  )
  const slowLine = <p className="m-0 text-[13px] text-warn-text" role="status">{i18nT('pages.settings.computerUseSetup.taking_longer')}</p>

  switch (view) {
    case 'intro': {
      const locked = config?.locked_by_policy === true
      title = i18nT('pages.settings.computerUseSetup.intro_title')
      body = (
        <>
          <p className="m-0">{i18nT('pages.settings.computerUseSetup.intro_body')}</p>
          <p className="m-0 text-muted">{i18nT('pages.settings.computerUseSetup.intro_body_restart')}</p>
          {locked && <p className="m-0 text-warn-text">{i18nT('pages.settings.computerUseSetup.intro_locked')}</p>}
        </>
      )
      actions = (
        <>
          <Btn type="button" onClick={close}>{i18nT('pages.settings.computerUseSetup.not_now')}</Btn>
          <Btn type="button" primary onClick={enable} disabled={busy || locked} busy={enableMut.isPending}>
            {i18nT('pages.settings.computerUseSetup.turn_on')}
          </Btn>
        </>
      )
      break
    }
    case 'install':
      title = i18nT('pages.settings.computerUseSetup.install_title')
      actions = (
        <Btn type="button" primary onClick={() => run('install')} disabled={busy} busy={actionMut.isPending}>
          {i18nT('pages.settings.computerUseSetup.install_action')}
        </Btn>
      )
      break
    case 'installing':
      title = i18nT('pages.settings.computerUseSetup.installing_title')
      body = expired ? slowLine : waitingLine(i18nT('pages.settings.computerUseSetup.installing_body'))
      actions = expired ? (
        <>
          {checkAgainBtn}
          <Btn type="button" primary onClick={() => run('install')} disabled={busy}>{i18nT('pages.settings.computerUseSetup.retry_install')}</Btn>
        </>
      ) : null
      break
    case 'install_failed':
      title = i18nT('pages.settings.computerUseSetup.install_failed_title')
      // One message: the specific reason (or the block), then the hosts to allow.
      body = <ErrorNotice askAgent message={blockedMessage || withReason(problem, i18nT('pages.settings.computerUseSetup.install_failed_body'))} />
      bodyShowsProblem = true
      actions = (
        <>
          <Btn type="button" primary={!builtinBtn} onClick={() => run('install')} disabled={busy} busy={actionMut.isPending && actionMut.variables === 'install'}>
            {i18nT('pages.settings.computerUseSetup.retry_install')}
          </Btn>
          {builtinBtn}
        </>
      )
      break
    case 'verify': {
      const running = checking
      title = i18nT('pages.settings.computerUseSetup.verify_title')
      // The check's picture is what makes macOS, or a Wayland desktop with the
      // downloaded driver, ask about sharing the screen, and an unanswered question
      // fails the check. The built-in driver captures nothing on Wayland.
      body = (
        <>
          {doc?.platform === 'macos' && doc.driver.kind === 'native' && (
            <p className="m-0" data-testid="cu-verify-allow-macos">
              {i18nT('pages.settings.computerUseSetup.verify_allow_macos')}
            </p>
          )}
          {doc?.session.kind === 'wayland' && doc.driver.kind !== 'native' && (
            <p className="m-0" data-testid="cu-verify-allow-wayland">
              {i18nT('pages.settings.computerUseSetup.wayland_note')}
            </p>
          )}
          {running || (state === 'validating' && !expired)
            ? waitingLine(i18nT('pages.settings.computerUseSetup.verify_running'))
            : privateState === 'starting' && !expired
              ? waitingLine(i18nT('pages.settings.computerUsePrivateDesktop.row_starting'))
              : expired
                ? slowLine
                : null}
        </>
      )
      // A check would race a start of the private desktop: until it ends the view only
      // waits, and offers Check again once the wait outlasts its bound.
      actions = privateDesktopStarting(doc) ? (expired ? checkAgainBtn : null) : (
        <Btn type="button" primary onClick={() => run('verify')} disabled={busy} busy={running}>
          {i18nT('pages.settings.computerUseSetup.verify_action')}
        </Btn>
      )
      break
    }
    case 'permission': {
      // `viewFor` picks this view only for a step, so the table has one here.
      if (!permission) break
      const pane: SetupPane = step === 'screen_recording' ? 'screen_recording' : 'accessibility'
      title = i18nT(permission.title.key, permission.title.vars)
      hint = permission.hint ? i18nT(permission.hint) : null
      // A step that asks for a restart is the fix for a check that failed here, and
      // it offers no check, so a failed check's step is not repeated under it.
      bodyShowsProblem = permission.need !== 'grant'
      body =
        permission.line === 'restart_cost' ? (
          <p className="m-0 text-muted" data-testid="cu-permission-restart-cost">
            {i18nT('pages.settings.computerUseSetup.restart_cost')}
          </p>
        ) : permission.line === 'grant_answer' && grantAsk.answer ? (
          // The dialog holds no draft, so the hand-off cannot lose anything.
          <GrantAnswerLine answer={grantAsk.answer} handoff testId="cu-permission-grant-answer" className="text-[13px]" />
        ) : null
      const button = (action: PermissionAction, primary: boolean) => {
        const label = i18nT(STEP_ACTION_LABEL[action])
        switch (action) {
          case 'run_check':
            // The readings are advisory, so the check itself says whether the grants work.
            return (
              <Btn key={action} type="button" primary={primary} onClick={runCheckFromGrant} disabled={busy} busy={checking} data-testid="cu-permission-run-check">
                {label}
              </Btn>
            )
          case 'open_settings':
            return (
              <Btn
                key={action}
                type="button"
                primary={primary}
                onClick={() => {
                  openSystemSettings(pane)
                  setGrantSince(Date.now())
                }}
                data-testid={`cu-permission-open-${pane}`}
              >
                {label}
                <ExternalLink size={13} aria-hidden="true" />
              </Btn>
            )
          case 'ask':
            return (
              <Btn key={action} type="button" primary={primary} onClick={grantAsk.ask} disabled={grantAsk.asking} busy={grantAsk.asking} data-testid="cu-permission-ask-accessibility">
                {label}
              </Btn>
            )
          default:
            return (
              <Btn key={action} type="button" primary={primary} onClick={close} data-testid="cu-permission-close">
                {label}
              </Btn>
            )
        }
      }
      // The primary on the right.
      actions = (
        <>
          {permission.secondary && button(permission.secondary, false)}
          {button(permission.primary, true)}
        </>
      )
      break
    }
    case 'ready':
      title = i18nT('pages.settings.computerUseSetup.ready_title')
      actions = (
        <Btn type="button" primary onClick={close}>
          {i18nT('pages.settings.computerUseSetup.done')}
        </Btn>
      )
      break
    case 'unavailable':
      // A launch the system blocked is not a driver that stopped answering.
      title = i18nT(blockedMessage ? 'pages.settings.computerUseSetup.blocked_title' : 'pages.settings.computerUseSetup.unavailable_title')
      body = blockedMessage ? <ErrorNotice askAgent message={blockedMessage} /> : null
      bodyShowsProblem = Boolean(blockedMessage && problem === blockedMessage)
      // Two actions at most: when the driver was blocked at launch, Restart driver
      // is the one retry and the built-in driver is the way forward.
      actions = (
        <>
          {!builtinBtn && checkAgainBtn}
          <Btn type="button" primary={!builtinBtn} onClick={() => run('restart_driver')} disabled={busy} busy={actionMut.isPending && actionMut.variables === 'restart_driver'}>
            {i18nT('pages.settings.computerUseSetup.restart_action')}
          </Btn>
          {builtinBtn}
        </>
      )
      break
    case 'session0':
      // The heading is the fix, so the server's sentence is not repeated under it;
      // the one line names the cause, the session the gateway runs in.
      title = i18nT('pages.settings.computerUseSetup.session0_title')
      body = (
        <p className="m-0 text-muted" data-testid="cu-setup-desktop">
          {i18nT('pages.settings.computerUseSetup.desktop_line', { kind: i18nT(sessionKindKey('session0')) })}
        </p>
      )
      bodyShowsProblem = true
      actions = checkAgainBtn
      break
    case 'no_desktop': {
      title = i18nT('pages.settings.computerUseSetup.no_desktop_title')
      // The body says what to do in the reader's language and replaces the
      // server's sentence: on a Mac one body per cause (with no cause the notice
      // gives the sentence), on Windows and for the downloaded Linux driver one
      // body. The built-in Linux driver's sentence names the cause (no DISPLAY,
      // the bus turned off), so there the notice is the body.
      const bodyKey =
        doc?.platform === 'macos'
          ? doc.session.cause
            ? MAC_NO_DESKTOP_BODY[doc.session.cause]
            : undefined
          : doc?.platform === 'windows'
            ? 'pages.settings.computerUseSetup.no_desktop_body_windows'
            : doc?.problem && doc.driver.kind === 'native'
              ? undefined
              : 'pages.settings.computerUseSetup.no_desktop_body_linux'
      body = bodyKey ? (
        <p className="m-0" data-testid="cu-no-desktop-body">
          {i18nT(bodyKey)}
        </p>
      ) : null
      bodyShowsProblem = Boolean(bodyKey)
      actions = checkAgainBtn
      break
    }
    case 'unsupported':
      // On a Mac the platform works; only the driver choice is refused, so the
      // heading names that rather than saying Computer Use is unavailable.
      title = i18nT(macosUpstream ? 'pages.settings.computerUseSetup.upstream_not_offered_macos_title' : 'pages.settings.computerUseSetup.unsupported_title')
      // The open-source driver is not offered on macOS: the body says so in the
      // reader's language, and the way forward is the built-in driver, one click away.
      body = macosUpstream ? <p className="m-0">{i18nT('pages.settings.computerUseSetup.upstream_not_offered_macos')}</p> : null
      bodyShowsProblem = macosUpstream
      actions =
        macosUpstream ? (
          <>
            <Btn type="button" onClick={close}>
              {i18nT('pages.settings.computerUseSetup.close')}
            </Btn>
            <Btn type="button" primary onClick={() => run('use_builtin_driver')} disabled={busy} busy={actionMut.isPending && actionMut.variables === 'use_builtin_driver'} data-testid="cu-use-builtin">
              {i18nT('pages.settings.computerUseSetup.use_builtin_action')}
            </Btn>
          </>
        ) : (
          <Btn type="button" onClick={close}>
            {i18nT('pages.settings.computerUseSetup.close')}
          </Btn>
        )
      break
    case 'error':
      title = i18nT('pages.settings.computerUseSetup.error_title')
      // A Mac check that failed, or had not ended, reads its one step
      // (`checkFailedKey`); the check's own reason stays in the card's Diagnostics.
      body = (
        <ErrorNotice
          askAgent
          message={problem || i18nT('pages.settings.computerUseSetup.error_body')}
          testId={checkFailedTextKey ? (doc?.problem?.code === 'verify_waiting' ? 'cu-verify-waiting-macos' : 'cu-verify-failed-macos') : undefined}
        />
      )
      bodyShowsProblem = true
      // Reset removes the open-source driver's install; the built-in driver has
      // none, so there it would change nothing.
      actions = (
        <>
          {doc?.driver.kind !== 'native' && (
            <Btn type="button" onClick={() => run('reset')} disabled={busy} data-testid="cu-reset">
              {i18nT('pages.settings.computerUseSetup.reset_action')}
            </Btn>
          )}
          {checkAgainBtn}
        </>
      )
      break
    case 'private_desktop': {
      // Its own view: Start where Reset and Restart driver cannot help.
      if (!doc) break
      const shown = privateDesktopView({
        doc,
        problem,
        busy,
        pending: actionMut.isPending ? actionMut.variables : undefined,
        run,
        close,
        checkAgainBtn,
        onActionError: setActionError,
        reread: () => void setupQ.refetch(),
      })
      title = shown.title
      hint = shown.hint ?? null
      body = shown.body
      actions = shown.actions
      bodyShowsProblem = true
      break
    }
    default:
      break
  }

  // The status read itself failed (network, gateway down): its own view, with
  // the one action that can fix it.
  if (setupQ.isError && !doc) {
    title = i18nT('pages.settings.computerUseSetup.error_title')
    body = <ErrorNotice askAgent message={i18nT('pages.settings.computerUseSetup.status_load_error')} />
    actions = checkAgainBtn
  }

  const heading = (
    <h3 id="cu-setup-view-title" ref={headingRef} tabIndex={-1} className="m-0 text-[15px] font-semibold text-text-strong outline-none">
      {title}
    </h3>
  )

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        maxWidth={560}
        data-testid="cu-setup-dialog"
        data-view={setupQ.isError && !doc ? 'load_error' : (view ?? 'loading')}
        // The hint's glyph would be the first focusable, and focus opens its tip:
        // land on the heading instead, as a new step does.
        onOpenAutoFocus={e => {
          if (!hint) return
          e.preventDefault()
          headingRef.current?.focus()
        }}
      >
        <DialogHeader>
          <DialogTitle>{i18nT('pages.settings.computerUseSetup.dialog_title')}</DialogTitle>
        </DialogHeader>
        <DialogBody>
          <div className="space-y-3 text-[13px] text-text">
            {doc && view !== 'intro' && <StepRail doc={doc} />}
            {!doc && !setupQ.isError ? (
              waitingLine(i18nT('pages.settings.computerUseSetup.loading'))
            ) : (
              <section aria-labelledby="cu-setup-view-title" className="space-y-2">
                {hint ? (
                  <div className="flex items-center gap-1.5">
                    {heading}
                    <span className="inline-flex" data-testid="cu-setup-hint">
                      <InfoTip text={hint} />
                    </span>
                  </div>
                ) : (
                  heading
                )}
                {body}
                {problem && !bodyShowsProblem && (
                  <div data-testid="cu-setup-problem">
                    <ErrorNotice askAgent message={problem} />
                  </div>
                )}
                {specNotRewritten && <AgentSpecNotRewrittenNotice />}
                {sessionsRestarted && <p className="m-0 text-muted">{i18nT('pages.settings.computerUsePanel.your_chat_sessions_were_restarted')}</p>}
              </section>
            )}
            {/* The dialog holds no draft, so the hand-off cannot lose anything. */}
            <ErrorNotice
              variant="inline"
              askAgent
              message={
                actionError ||
                // A failed refresh keeps the last document on screen: say so rather
                // than show it as live.
                (doc && setupQ.isError ? i18nT('pages.settings.computerUseSetup.status_load_error') : null)
              }
            />
          </div>
        </DialogBody>
        {actions && (
          <DialogFooter>
            <div className="flex flex-wrap justify-end gap-2" data-testid="cu-setup-actions">
              {actions}
            </div>
          </DialogFooter>
        )}
      </DialogContent>
    </Dialog>
  )
}
