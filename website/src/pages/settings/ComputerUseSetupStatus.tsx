import { useId, useRef, useState, type Dispatch, type SetStateAction } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { motion } from 'framer-motion'
import { SettingsSection, SettingsCard, SettingsToggle } from '../../components/settings'
import { AppWindow, AppWindowMac, CircleHelp, ExternalLink, FileTerminal, RotateCcw, SquareTerminal, type LucideIcon } from 'lucide-react'
import { Badge, Btn, FormSkeleton } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'
import type { ComputerUsePermissions, ComputerUseSetupDoc } from '../../api/client'
import type { ComputerUseResponsibleApp } from '../../api/client/browserAndComputerUse'
import { i18nT } from '../../i18n/t'
import { useComputerUseSetupAction, useComputerUseSetupQuery } from '../../hooks/useComputerUseSetup'
import {
  GRANT_ANSWER_KEY,
  canAskForGrant,
  canRequestGrant,
  checkFailedKey,
  grantAnswerFailed,
  grantStep,
  holderName,
  isHolderKind,
  macosCheckPassed,
  openSystemSettings,
  permissionStep,
  privateDesktopPollInterval,
  privateDesktopReplacesSession,
  privateDesktopStarting,
  problemText,
  readinessFor,
  requestGrant,
  retriesCheck,
  namesRetiredDriver,
  runsDesktopCheck,
  sessionKindKey,
  ASK_LABEL,
  STEP_ACTION_LABEL,
  type AskableGrant,
  type GrantAnswer,
  type HolderKind,
  type PermissionStep,
  type Readiness,
} from './computerUseSetup'

const READINESS_KEY: Record<Readiness, string> = {
  off: 'pages.settings.computerUseSetup.readiness_off',
  ready: 'pages.settings.computerUseSetup.readiness_ready',
  needs_permission: 'pages.settings.computerUseSetup.readiness_needs_permission',
  needs_setup: 'pages.settings.computerUseSetup.readiness_needs_setup',
  attention: 'pages.settings.computerUseSetup.readiness_attention',
  unavailable: 'pages.settings.computerUseSetup.readiness_unavailable',
}
const READINESS_VARIANT: Record<Readiness, 'ok' | 'warn' | 'err' | 'muted'> = {
  off: 'muted',
  ready: 'ok',
  needs_permission: 'warn',
  needs_setup: 'warn',
  attention: 'err',
  unavailable: 'muted',
}

/** The config payload's grant tokens (`GET /api/computer-use/config` `permissions`). */
const PERM_KEY: Record<string, string> = {
  granted: 'pages.settings.computerUseSetup.perm_granted',
  missing: 'pages.settings.computerUseSetup.perm_missing',
  unknown: 'pages.settings.computerUseSetup.perm_unknown',
  unsupported: 'pages.settings.computerUseSetup.perm_not_applicable',
}

const CAPABILITY_KEY: Record<keyof ComputerUseSetupDoc['capabilities'], string> = {
  observe_tree: 'pages.settings.computerUseSetup.cap_observe_tree',
  screenshot: 'pages.settings.computerUseSetup.cap_screenshot',
  background_input: 'pages.settings.computerUseSetup.cap_background_input',
  foreground_input: 'pages.settings.computerUseSetup.cap_foreground_input',
  window_capture: 'pages.settings.computerUseSetup.cap_window_capture',
}

/** The glyph for the kind of app macOS holds responsible for the grants
 *  (`permissions.responsible.kind`); the line names it. */
const HOLDER_ICON: Record<HolderKind, LucideIcon> = {
  this_app: AppWindow,
  terminal: SquareTerminal,
  other_app: AppWindowMac,
  program: FileTerminal,
}

/** The glyph for macOS's answer: the holder's kind, a `self` answer, or none named. */
function holderIcon(responsible: ComputerUseResponsibleApp | undefined): { kind: string; icon: LucideIcon } {
  const kind = responsible?.kind
  if (isHolderKind(kind) && responsible?.name) return { kind, icon: HOLDER_ICON[kind] }
  if (kind === 'self') return { kind, icon: RotateCcw }
  return { kind: 'unknown', icon: CircleHelp }
}

/** The line under the first missing grant's row: the dialog's heading for the same
 *  step (`permissionStep`), with its hint, the other thing to do where another app
 *  started Kiro Crew, and, where that heading asks for a restart, what the restart
 *  does to open chats. */
function ResponsibleLine({ responsible, step }: { responsible: ComputerUseResponsibleApp | undefined; step: PermissionStep }) {
  const { kind, icon: Icon } = holderIcon(responsible)
  return (
    <div className="flex items-start gap-1.5 pb-1 text-[12px] text-muted">
      <Icon size={13} aria-hidden="true" className="mt-0.5 shrink-0" />
      <div>
        <div className="flex items-center gap-1">
          <p className="m-0" data-testid="cu-status-responsible" data-kind={kind}>
            {i18nT(step.title.key, step.title.vars)}
          </p>
          {step.hint && (
            <span className="inline-flex" data-testid="cu-status-hint">
              <InfoTip text={i18nT(step.hint)} />
            </span>
          )}
        </div>
        {step.instead && (
          <p className="m-0" data-testid="cu-status-instead">
            {i18nT(step.instead)}
          </p>
        )}
        {step.line === 'restart_cost' && (
          <p className="m-0" data-testid="cu-status-restart-cost">
            {i18nT('pages.settings.computerUseSetup.restart_cost')}
          </p>
        )}
      </div>
    </div>
  )
}

/** Whether a click in this window can have macOS ask (`canAskForGrant`): one
 *  reading, which the card and the dialog share; a yes is kept. */
const GRANT_ASKABLE_QK = ['computer-use-grant-askable']
/** Whether the app last answered an ask `not_owner`, shared by the card and the
 *  dialog and kept when the one that asked has closed. */
const GRANT_NOT_OWNER_QK = ['computer-use-grant-not-owner']

type GrantAnswers = Partial<Record<AskableGrant, GrantAnswer | 'asking'>>
/** The last answer for each grant, or that it is asked, held by a host whose rows can leave the screen. */
export type KeptGrantAnswers = [GrantAnswers, Dispatch<SetStateAction<GrantAnswers>>]

/** Ask macOS for `grant` through the desktop app, for one button's click
 *  handler: the answer to show and whether the ask is still out. `onAsked` runs
 *  when the person is now in macOS's request or System Settings: after an ask,
 *  now or earlier in the app's run, the app opens the grant's pane. */
export function useGrantRequest(grant: AskableGrant, onAsked?: (answer: GrantAnswer) => void, kept?: KeptGrantAnswers): { asking: boolean; answer: GrantAnswer | null; ask: () => void } {
  const own = useState<GrantAnswers>({})
  const [answers, setAnswers] = kept ?? own
  const queryClient = useQueryClient()
  // Only from a click: the desktop app refuses a call no real click came just before.
  const ask = () => {
    setAnswers(now => ({ ...now, [grant]: 'asking' }))
    void requestGrant(grant).then(next => {
      setAnswers(now => ({ ...now, [grant]: next }))
      if (next !== 'no_click' && next !== 'unsupported') queryClient.setQueryData(GRANT_NOT_OWNER_QK, next === 'not_owner')
      if (next === 'asked' || next === 'already_asked' || next === 'already_granted') onAsked?.(next)
    })
  }
  const answer = answers[grant] ?? null
  return { asking: answer === 'asking', answer: answer === 'asking' ? null : answer, ask }
}

/** Ask macOS for `grant` through the desktop app (`useGrantRequest`), and
 *  whether the button is `offered`: only where a click can ask, so never on a
 *  gateway the desktop app did not start, and never before that is known.
 *  `ownsGateway` is that reading, unless the app last answered an ask `not_owner`. */
export function useGrantAsk(grant: AskableGrant, onAsked?: () => void): { asking: boolean; answer: GrantAnswer | null; offered: boolean; ownsGateway: boolean; ask: () => void } {
  const { asking, answer, ask } = useGrantRequest(grant, onAsked && (() => onAsked()))
  // A no can be a gateway still starting or a slow check, so it is read again when
  // the card or the dialog next opens; a yes is kept.
  const askable = useQuery({ queryKey: GRANT_ASKABLE_QK, queryFn: canAskForGrant, enabled: canRequestGrant(), retry: false, staleTime: q => (q.state.data ? Infinity : 0) })
  // Never fetched and never dropped: only an answer to an ask changes it.
  const notOwner = useQuery({ queryKey: GRANT_NOT_OWNER_QK, queryFn: () => false, initialData: false, enabled: false, gcTime: Infinity })
  // After any answer but no_click, no later click can have macOS ask: it asks once
  // per run, not for a grant already on, and never for an app that cannot ask.
  return { asking, answer, offered: askable.data === true && (answer === null || answer === 'no_click'), ownsGateway: askable.data === true && !notOwner.data, ask }
}

/** The desktop app's answer to an ask, on the card and in the dialog: a refused
 *  or failed ask through `ErrorNotice`, its hand-off in the neutral link colour
 *  so it does not read as part of the error, any other answer as status.
 *  `not_owner` names `holder`, the app macOS holds responsible (`holderName` of
 *  the gateway's `permissions.responsible`), when the host has it, and says "the
 *  app that started" Kiro Crew otherwise. `button` is the label of the button
 *  that asked, which `no_click` names. `handoff` is the host's decision, as for
 *  its other notices. */
export function GrantAnswerLine({ answer, handoff, testId, className = '', button, holder = '' }: { answer: GrantAnswer; handoff: boolean; testId: string; className?: string; button: string; holder?: string }) {
  const text = answer === 'not_owner' && holder
    ? i18nT('pages.settings.computerUseSetup.grant_not_owner_named', { app: holder })
    : i18nT(GRANT_ANSWER_KEY[answer], { button })
  if (grantAnswerFailed(answer)) {
    return (
      <div className={className} data-testid={testId} data-answer={answer}>
        <ErrorNotice variant="inline" askAgent={handoff} askAgentTone="neutral" message={text} />
      </div>
    )
  }
  return (
    <p className={`m-0 text-text ${className}`} role="status" data-testid={testId} data-answer={answer}>
      {text}
    </p>
  )
}

function permLabel(value: string): string {
  return i18nT(Object.prototype.hasOwnProperty.call(PERM_KEY, value) ? PERM_KEY[value] : PERM_KEY.unknown)
}

/** A grant row's badge: a missing reading is the step to take. */
function permVariant(value: string): 'ok' | 'warn' | 'muted' {
  if (value === 'granted') return 'ok'
  return value === 'missing' ? 'warn' : 'muted'
}

/** The built-in driver, or none for a document that names no driver (a status read
 *  that failed). */
function driverLabel(doc: ComputerUseSetupDoc): string {
  return i18nT(doc.driver.kind === 'native' ? 'pages.settings.computerUseSetup.driver_builtin' : 'pages.settings.computerUseSetup.driver_not_installed')
}

function Row({ label, children, testId }: { label: string; children: React.ReactNode; testId?: string }) {
  return (
    <div className="flex items-center justify-between gap-3 py-1.5" data-testid={testId}>
      <span className="text-[13px] text-text">{label}</span>
      <span className="flex min-w-0 items-center gap-2 text-right text-[13px] text-muted">{children}</span>
    </div>
  )
}

type PrivateDesktopBlock = NonNullable<ComputerUseSetupDoc['private_desktop']>

/** The private desktop row's line while the key is on: what the desktop is doing, which
 *  the switch alone cannot say. "On, but not running." is for a desktop that failed,
 *  stopped three times, could not stop its programs or cannot run here, and the card's
 *  problem line under the row names the cause. Off has no line, since the switch
 *  already says it. Literal keys so the i18n checker resolves every one. */
const PRIVATE_STATUS_KEY: Record<Exclude<PrivateDesktopBlock['state'], 'off'>, string> = {
  running: 'pages.settings.computerUsePrivateDesktop.status_running',
  idle: 'pages.settings.computerUsePrivateDesktop.row_idle',
  starting: 'pages.settings.computerUsePrivateDesktop.row_starting',
  failed: 'pages.settings.computerUsePrivateDesktop.status_not_running',
  latched: 'pages.settings.computerUsePrivateDesktop.status_not_running',
  stuck: 'pages.settings.computerUsePrivateDesktop.status_not_running',
  unavailable: 'pages.settings.computerUsePrivateDesktop.status_not_running',
}

/** While Computer Use is off (the document `disabled`) nothing can start the desktop: a
 *  waiting one starts once Computer Use is on, and so does a start the owner took just
 *  before, which it stops rather than runs. Neither is a fault, so neither reads as one. */
function privateLineKey(doc: ComputerUseSetupDoc, state: Exclude<PrivateDesktopBlock['state'], 'off'>): string {
  if (doc.state === 'disabled' && (state === 'idle' || state === 'starting')) return 'pages.settings.computerUsePrivateDesktop.row_computer_use_off'
  return PRIVATE_STATUS_KEY[state]
}

/** The row of a Linux gateway's private desktop, wherever the document carries its
 *  block, with the key on or off: the setting's own switch, at the saved setting, with
 *  what the desktop is doing as its line while the key is on (the block's `off` is the
 *  saved key's alone, whatever Computer Use is). Switching it on posts
 *  nothing: it opens the setup dialog (`onOpenSetup`) on the private desktop's own
 *  view, where the line on who can reach it sits above Start, so the switch reads on
 *  only once a Start went through. Switching it off posts the stop action, which closes
 *  the apps of a running desktop and cancels a start; the document it answers with is
 *  what shows next, so a refused stop leaves the switch on and the row stays. Off, it
 *  turns on only where Start is offered and the organization's policy allows it
 *  (`locked`). A stop that did not go through offers the agent hand-off where the
 *  card's other notices do (`handoff`). */
function PrivateDesktopRow({ doc, locked, handoff = false, onOpenSetup }: { doc: ComputerUseSetupDoc; locked: boolean; handoff?: boolean; onOpenSetup: () => void }) {
  const actionMut = useComputerUseSetupAction()
  const block = doc.private_desktop
  if (!block) return null
  const on = block.state !== 'off'
  return (
    <div data-testid="cu-private-row" data-state={block.state}>
      <SettingsToggle
        /* no-config-key: the key lives in the keystone computer_use.json, which only the setup route's Start and Stop write */
        label={i18nT('pages.settings.computerUsePrivateDesktop.label')}
        description={block.state === 'off' ? undefined : <span data-testid="cu-private-status">{i18nT(privateLineKey(doc, block.state))}</span>}
        checked={on}
        disabled={!on && (locked || !block.offered)}
        busy={actionMut.isPending}
        onChange={next => (next ? onOpenSetup() : actionMut.mutate('stop_private_desktop'))}
      />
      <ErrorNotice
        variant="inline"
        className="pt-1"
        askAgent={handoff}
        testId="cu-private-stop-error"
        message={actionMut.isError ? i18nT('pages.settings.computerUseSetup.action_failed') : null}
      />
    </div>
  )
}

/**
 * Settings -> Computer Use, the setup status card: what is ready at a glance,
 * one primary action for whatever is missing, restart for a driver that is
 * installed, and diagnostics folded away.
 *
 * Reads the shared setup document, and again while the private desktop starts
 * or is stuck (`privateDesktopPollInterval`); the dialog it opens polls the rest.
 * The macOS grant rows read `permissions`, the config payload's out-of-process
 * probe, which the panel's config query re-polls on macOS until both grants
 * settle or its bound runs out.
 */
export function ComputerUseSetupStatus({
  onOpenSetup,
  onOpenSystemSettings,
  permissions,
  locked = false,
  part = 'all',
  handoff = false,
}: {
  onOpenSetup: () => void
  /** Called after an Open System Settings click, or an Accessibility ask that
   *  macOS answered, so the panel can restart its grant poll's bound while the
   *  user is in macOS's prompt or System Settings. */
  onOpenSystemSettings?: () => void
  permissions: ComputerUsePermissions
  /** The page is locked by policy: no setup step can help, so no primary button. */
  locked?: boolean
  /** `summary`: the status row, the problem and the one primary button, for
   *  the panel's main card. `details`: the rows, Run check and
   *  the diagnostics, for More. `all` (default): both, in their own section. */
  part?: 'all' | 'summary' | 'details'
  /** No hand-off by default: the full panel mounts this card beside its unsaved
   *  `draftNodes` / `draftWidth` limit drafts. */
  handoff?: boolean
}) {
  // The private desktop's state and when it began, so its poll keeps the dialog's bound.
  const moving = useRef<{ state?: string; since: number }>({ since: Date.now() })
  const setupQ = useComputerUseSetupQuery({
    refetchInterval: d => {
      const state = d?.private_desktop?.state
      if (state !== moving.current.state) moving.current = { state, since: Date.now() }
      return privateDesktopPollInterval(d, moving.current.since, Date.now())
    },
  })
  const actionMut = useComputerUseSetupAction()
  const doc = setupQ.data
  // The first grant that reads missing, Accessibility before Screen Recording, as the
  // dialog walks them. Its line and buttons sit under its own row.
  const missingPane =
    doc?.driver.kind === 'native' ? (['accessibility', 'screen_recording'] as const).find(p => permissions[p] === 'missing') : undefined
  // The person is now in macOS's prompt or System Settings: restart the grant poll's bound.
  const { asking, answer: grantAnswer, offered: askOffered, ownsGateway, ask: askForGrant } = useGrantAsk(missingPane ?? 'accessibility', onOpenSystemSettings)
  // When Accessibility turns on, the grant line and buttons move to Screen Recording's row as one element.
  const grantHelpLayoutId = useId()

  const wrap = (body: React.ReactNode) =>
    part === 'all' ? (
      <SettingsSection title={i18nT('pages.settings.computerUseSetup.status_title')}>
        <SettingsCard index={1}>{body}</SettingsCard>
      </SettingsSection>
    ) : (
      <>{body}</>
    )
  // A failed re-read while a document is held keeps the card (notice below); only a
  // read that never answered is an error page.
  if (setupQ.isError && !doc) {
    if (part === 'details') return null
    return wrap(
      <div className="flex flex-wrap items-center gap-3">
        <ErrorNotice className="flex-1 min-w-[16rem]" askAgent={handoff} message={i18nT('pages.settings.computerUseSetup.status_load_error')} />
        <Btn onClick={() => setupQ.refetch()}>{i18nT('pages.settings.computerUseSetup.check_again')}</Btn>
      </div>,
    )
  }
  if (!doc) {
    return part === 'details' ? null : wrap(<FormSkeleton rows={['field']} />)
  }
  const summary = part !== 'details'
  const details = part !== 'summary'

  const readiness = readinessFor(doc, permissions)
  const checkFailedTextKey = checkFailedKey(doc)
  const missingStep = grantStep(doc, permissions)
  const problem = problemText(doc, missingStep, checkFailedTextKey ? i18nT(checkFailedTextKey) : null)
  const macos = doc.platform === 'macos'
  // A passed check is Ready whatever the probe reads, so the card shows no grant row
  // then: Ready is the one status.
  const grantRows = macos && !macosCheckPassed(doc)
  const desktop = doc.platform === 'windows' || doc.platform === 'linux'
  // While the private desktop starts, no control but its row's switch acts on it.
  const starting = privateDesktopStarting(doc)
  const primaryKey = locked || starting
    ? null
    : readiness === 'off'
      ? 'pages.settings.computerUseSetup.set_up_action'
      : readiness === 'needs_setup' || readiness === 'attention' || readiness === 'needs_permission'
        ? 'pages.settings.computerUseSetup.continue_setup'
        : null
  // Run check exercises the driver's desktop check, where that driver has one: once
  // setup is ready, or after a check that did not pass. Read from the document alone,
  // so no grant reading, advisory as it is, can hide it.
  const checked = doc.state === 'ready' && !doc.problem
  // While the private desktop starts, a check would race the start.
  const canVerify = !starting && (checked || retriesCheck(doc)) && runsDesktopCheck(doc)
  // The rows are the last ones read. The More card (`details`) shows no notice: the
  // summary beside it carries it. Hand-off follows `handoff`, as for every notice here.
  const rereadFailed = setupQ.isError && summary ? (
    <div className="mb-2 flex flex-wrap items-center gap-3" data-testid="cu-status-reread-error">
      <ErrorNotice className="flex-1 min-w-[16rem]" askAgent={handoff} message={i18nT('pages.sessionsTab.could_not_refresh')} />
      <Btn onClick={() => setupQ.refetch()}>{i18nT('pages.settings.computerUseSetup.check_again')}</Btn>
    </div>
  ) : null

  // The first missing grant's step, from the dialog's table: its line and hint under
  // that grant's row, and its grant buttons there, each on a click only: the desktop
  // app's ask for it while a click can still ask, and that grant's pane.
  // Run check sits with the card's other actions, and a step that asks for a restart
  // offers Close alone, so it gets no grant button here.
  const grantStepHere = missingPane ? permissionStep(missingPane, permissions.responsible, askOffered, { ownsGateway }) : null
  // Under a Needs permission badge, the grant it waits on and the app to turn it on
  // for: the dialog's heading for that step, and the other thing to do. Where the
  // rows show too, both already sit under the grant's own row.
  const badgeGrant = readiness === 'needs_permission' && !details ? missingStep : null
  const badgeStep = badgeGrant ? permissionStep(badgeGrant, permissions.responsible, false, { ownsGateway }) : null
  const grantActions = grantStepHere ? [grantStepHere.primary, grantStepHere.secondary].filter(a => a === 'ask' || a === 'open_settings') : []
  const grantHelp = missingPane && grantStepHere ? (
    <motion.div layoutId={grantHelpLayoutId} data-testid="cu-status-grant-help" data-pane={missingPane} data-need={grantStepHere.need}>
      <ResponsibleLine responsible={permissions.responsible} step={grantStepHere} />
      {grantActions.length > 0 && (
        <div className="flex flex-wrap gap-2 pb-1" data-testid="cu-status-grant-actions">
          {grantActions.map(action =>
            action === 'ask' ? (
              <Btn key={action} onClick={askForGrant} disabled={asking} busy={asking} data-testid={`cu-status-ask-${missingPane}`}>
                {i18nT(ASK_LABEL[missingPane])}
              </Btn>
            ) : (
              <Btn
                key={action}
                onClick={() => {
                  openSystemSettings(missingPane)
                  onOpenSystemSettings?.()
                }}
                data-testid={`cu-status-open-${missingPane}`}
              >
                {i18nT(STEP_ACTION_LABEL.open_settings)}
                <ExternalLink size={13} aria-hidden="true" />
              </Btn>
            ),
          )}
        </div>
      )}
      {/* No hand-off unless `handoff`: More, where this row shows, holds the limit drafts. */}
      {grantStepHere.line === 'grant_answer' && grantAnswer && (
        <GrantAnswerLine answer={grantAnswer} handoff={handoff} button={i18nT(ASK_LABEL[missingPane])} holder={holderName(permissions.responsible)} testId="cu-status-grant-answer" className="pb-1 text-[12px]" />
      )}
    </motion.div>
  ) : null

  return wrap(
        <div data-testid="cu-setup-status" data-state={doc.state} data-part={part}>
          {rereadFailed}
          {summary && (
            <>
          <Row label={i18nT('pages.settings.computerUseSetup.row_status')}>
            <Badge variant={READINESS_VARIANT[readiness]}>{i18nT(READINESS_KEY[readiness])}</Badge>
          </Row>
          {badgeStep && (
            <p className="m-0 pb-1 text-right text-[12px] text-muted" data-testid="cu-status-badge-grant">
              {i18nT(badgeStep.title.key, badgeStep.title.vars)}
            </p>
          )}
          {badgeStep?.instead && (
            <p className="m-0 pb-1 text-[12px] text-muted" data-testid="cu-status-badge-instead">
              {i18nT(badgeStep.instead)}
            </p>
          )}
          <PrivateDesktopRow doc={doc} locked={locked} handoff={handoff} onOpenSetup={onOpenSetup} />
          {problem && (
            <div className="pt-1" data-testid="cu-status-problem">
              <ErrorNotice variant="inline" askAgent={handoff} message={problem} />
            </div>
          )}
              <div className="flex flex-wrap items-center gap-2 pt-2">
            {primaryKey && (
              <Btn primary onClick={onOpenSetup} data-testid="cu-open-setup">
                {i18nT(primaryKey)}
              </Btn>
            )}
              </div>
            </>
          )}
          {details && (
            <>
          <Row label={i18nT('pages.settings.computerUseSetup.row_os')}>
            {i18nT(readiness === 'unavailable' ? 'pages.settings.computerUseSetup.os_unsupported' : 'pages.settings.computerUseSetup.os_supported')}
          </Row>
          {!namesRetiredDriver(doc) && (
            <Row label={i18nT('pages.settings.computerUseSetup.row_driver')} testId="cu-status-driver">
              {driverLabel(doc)}
            </Row>
          )}
          {grantRows && (
            <>
              <Row label={i18nT('pages.settings.computerUseSetup.row_accessibility')} testId="cu-status-accessibility">
                <Badge variant={permVariant(permissions.accessibility)}>
                  {permLabel(permissions.accessibility)}
                </Badge>
              </Row>
              {missingPane === 'accessibility' && grantHelp}
              <Row label={i18nT('pages.settings.computerUseSetup.row_screen_recording')} testId="cu-status-screen-recording">
                <Badge variant={permVariant(permissions.screen_recording)}>
                  {permLabel(permissions.screen_recording)}
                </Badge>
              </Row>
              {missingPane === 'screen_recording' && grantHelp}
            </>
          )}
          {desktop && (
            <Row label={i18nT('pages.settings.computerUseSetup.row_session')} testId="cu-status-session">
              {i18nT(sessionKindKey(doc.session.kind))}
            </Row>
          )}
              <div className="flex flex-wrap items-center gap-2 pt-2">
            {canVerify && (
              <Btn onClick={() => actionMut.mutate('verify')} disabled={actionMut.isPending} busy={actionMut.isPending && actionMut.variables === 'verify'}>
                {i18nT('pages.settings.computerUseSetup.verify_action')}
              </Btn>
            )}
              </div>
              {/* Run check is this instance's mutation, so its failure shows here. */}
              <ErrorNotice variant="inline" askAgent={handoff} message={actionMut.isError ? i18nT('pages.settings.computerUseSetup.action_failed') : null} />
          <details className="pt-2 text-[12px] text-muted" data-testid="cu-status-diagnostics">
            <summary className="cursor-pointer select-none text-[13px] text-text">{i18nT('pages.settings.computerUseSetup.diagnostics_title')}</summary>
            <p className="m-0 py-1">{i18nT('pages.settings.computerUseSetup.diag_hint')}</p>
            <dl className="m-0 grid grid-cols-[max-content_1fr] gap-x-3 gap-y-0.5">
              <dt>{i18nT('pages.settings.computerUseSetup.diag_state')}</dt>
              <dd className="m-0 font-mono" translate="no">{doc.state}</dd>
              <dt>{i18nT('pages.settings.computerUseSetup.diag_platform')}</dt>
              <dd className="m-0 font-mono" translate="no">{doc.platform}</dd>
              <dt>{i18nT('pages.settings.computerUseSetup.row_driver')}</dt>
              <dd className="m-0 font-mono" translate="no">{doc.driver.kind}</dd>
              <dt>{i18nT('pages.settings.computerUseSetup.row_session')}</dt>
              <dd className="m-0 font-mono" translate="no">{[doc.session.kind, doc.session.detail].filter(Boolean).join(': ')}</dd>
              {/* The backend's own reason, as the agent and the CLI read it, where a notice says the step instead. */}
              {doc.problem && (
                <>
                  <dt>{i18nT('pages.settings.computerUseSetup.diag_problem')}</dt>
                  <dd className="m-0 font-mono" translate="no" data-testid="cu-status-diag-problem">
                    {[doc.problem.code, doc.problem.message].filter(Boolean).join(': ')}
                  </dd>
                </>
              )}
              {(Object.keys(CAPABILITY_KEY) as (keyof ComputerUseSetupDoc['capabilities'])[]).map(key => (
                <div key={key} className="contents">
                  <dt>{i18nT(CAPABILITY_KEY[key])}</dt>
                  <dd className="m-0">{i18nT(doc.capabilities[key] ? 'pages.settings.computerUseSetup.yes' : 'pages.settings.computerUseSetup.no')}</dd>
                </div>
              ))}
            </dl>
            {/* The backend's standing limits are reference, written for the agent too, so they stay folded here. */}
            {doc.limitations.length > 0 && !privateDesktopReplacesSession(doc) && (
              <div className="pt-2" data-testid="cu-status-limitations">
                <p className="m-0 text-text">{i18nT('pages.settings.computerUseSetup.limitations_title')}</p>
                <ul className="m-0 list-disc pl-5">
                  {doc.limitations.map(item => <li key={item}>{item}</li>)}
                </ul>
              </div>
            )}
          </details>
            </>
          )}
        </div>,
  )
}
