import { Fragment, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Trans } from 'react-i18next'
import {
  AlertTriangle,
  Check,
  ChevronRight,
  Copy,
  Download,
  ExternalLink,
  Globe,
  Hourglass,
  LockKeyhole,
  LogIn,
  Play,
  QrCode,
  RefreshCw,
  Share2,
  ShieldAlert,
  ShieldCheck,
  ShieldOff,
  Smartphone,
} from 'lucide-react'
import {
  api,
  type TailnetMobileData,
  type TailnetMobileOverride,
  type TailnetMobileQr,
  type TailnetMobileStep,
} from '../api/client'
import { Badge, Btn, Card, CardTitle } from './ui'
import Clickable from './Clickable'
import ErrorNotice from './ErrorNotice'
import { useConfirm } from './ConfirmDialog'
import { SettingRef } from './settingRef/SettingRef'
import { i18nT } from '../i18n/t'
import { WorkConfirmDeclined } from '../utils/workInFlight'
import { reportForError, type ErrorReport } from '../utils/errorReport'
import { copyToClipboard } from '../utils/clipboard'
import { useAppSelector } from '../store'
import { useLinkRedeemed } from '../hooks/useLinkRedeemed'

/** Copy-to-clipboard button with a transient confirmation tick.
 *
 *  Routed through the shared `copyToClipboard` helper and AWAITED. The previous
 *  form called `navigator.clipboard?.writeText(value)` and then set the tick
 *  unconditionally: on a non-secure origin `clipboard` is `undefined`, so the
 *  optional chain short-circuits, nothing is written, and the user is shown a
 *  success tick over an empty clipboard. That lands hardest on the `ready`
 *  address — the one string the whole feature exists to hand to a phone.
 */
function CopyBtn({ value, label }: { value: string; label: string }) {
  const [done, setDone] = useState(false)
  return (
    <Btn
      aria-label={label}
      onClick={async () => {
        // `copyToClipboard` resolves a boolean (false = the legacy fallback
        // reported failure) and never rejects, so the boolean must suppress the
        // tick. It carries a textarea fallback for the non-secure-origin case,
        // which is why it is used instead of touching `navigator.clipboard`
        // here.
        if ((await copyToClipboard(value)) === false) return
        setDone(true)
        window.setTimeout(() => setDone(false), 1500)
      }}
    >
      {done ? <Check className="lucide-inline" /> : <Copy className="lucide-inline" />}
      {label}
    </Btn>
  )
}

/** The per-step icon. Kept beside the step union so a new step cannot be added
 *  without choosing one.
 *
 *  None of these may be `Smartphone`: the card title already carries it, and a
 *  step that repeats it renders two identical icons stacked, which reads as a
 *  rendering fault rather than as emphasis. */
const STEP_ICON: Record<TailnetMobileStep, typeof Smartphone> = {
  policy_off: ShieldOff,
  pinned: ShieldOff,
  untrusted_cli: ShieldAlert,
  install: Download,
  start_daemon: Play,
  sign_in: LogIn,
  approve_device: Hourglass,
  enable_magicdns: Globe,
  enable_https: LockKeyhole,
  trust_off: ShieldCheck,
  restart_gateway: RefreshCw,
  occupied: AlertTriangle,
  publish: Share2,
  ready: QrCode,
}

/** Full catalog keys per step, as literals so the i18n key checker can resolve
 *  them statically (a computed `components.tailnetMobile.${step}.title` cannot
 *  be verified and the strict gate rejects it). */
const STEP_TITLE_KEY: Record<TailnetMobileStep, string> = {
  policy_off: 'components.tailnetMobile.policy_off_title',
  pinned: 'components.tailnetMobile.pinned_title',
  untrusted_cli: 'components.tailnetMobile.untrusted_cli_title',
  install: 'components.tailnetMobile.install_title',
  start_daemon: 'components.tailnetMobile.start_daemon_title',
  sign_in: 'components.tailnetMobile.sign_in_title',
  approve_device: 'components.tailnetMobile.approve_device_title',
  enable_magicdns: 'components.tailnetMobile.enable_magicdns_title',
  enable_https: 'components.tailnetMobile.enable_https_title',
  trust_off: 'components.tailnetMobile.trust_off_title',
  restart_gateway: 'components.tailnetMobile.restart_gateway_title',
  occupied: 'components.tailnetMobile.occupied_title',
  publish: 'components.tailnetMobile.publish_title',
  ready: 'components.tailnetMobile.ready_title',
}

const STEP_BODY_KEY: Record<TailnetMobileStep, string> = {
  policy_off: 'components.tailnetMobile.policy_off_body',
  pinned: 'components.tailnetMobile.pinned_body',
  untrusted_cli: 'components.tailnetMobile.untrusted_cli_body',
  install: 'components.tailnetMobile.install_body',
  start_daemon: 'components.tailnetMobile.start_daemon_body',
  sign_in: 'components.tailnetMobile.sign_in_body',
  approve_device: 'components.tailnetMobile.approve_device_body',
  enable_magicdns: 'components.tailnetMobile.enable_magicdns_body',
  enable_https: 'components.tailnetMobile.enable_https_body',
  trust_off: 'components.tailnetMobile.trust_off_body',
  restart_gateway: 'components.tailnetMobile.restart_gateway_body',
  occupied: 'components.tailnetMobile.occupied_body',
  publish: 'components.tailnetMobile.publish_body',
  ready: 'components.tailnetMobile.ready_body',
}

/** Which steps are a normal part of setting mobile access up (neutral framing)
 *  versus a state that needs attention. Drives the badge only. */
const ATTENTION_STEPS = new Set<TailnetMobileStep>([
  'occupied',
  'policy_off',
  'pinned',
  'untrusted_cli',
])

/** Steps whose `detail` is ABOUT that step, so surfacing the daemon's verbatim
 *  text helps rather than confuses.
 *
 *  Deliberately not every step. `detail` carries whichever of the serve state or
 *  the daemon probe spoke last, so on `trust_off` / `restart_gateway` — whose
 *  remedy is a config switch or a restart — it renders a line about port 443
 *  occupancy that has nothing to do with the action being asked for. A guidance
 *  card that pairs the right instruction with an unrelated technical sentence
 *  reads as though the two are connected, which is worse than omitting it. */
const DETAIL_STEPS = new Set<TailnetMobileStep>([
  'pinned',
  'start_daemon',
  'sign_in',
  'enable_magicdns',
  'occupied',
])

/** Whether the operator has opened the install invitation before.
 *
 *  A UI-local preference, so it lives in localStorage next to the other `mc-*`
 *  view state rather than in `config.json`: it describes one browser's idea of
 *  how much of a card to show, not anything the gateway acts on, and putting it
 *  in the shared config would sync a display choice across every device that
 *  reaches this dashboard. */
const INVITE_EXPANDED_LS_KEY = 'mc-tailnet-mobile-invite-expanded'

/** Steps the dashboard can finish without sending the operator elsewhere.
 *
 * Tailscale installation, daemon startup, sign-in, device approval, MagicDNS,
 * and tailnet-wide HTTPS consent remain explicit prerequisites because the
 * gateway cannot safely complete them on a user's behalf. Once those are
 * satisfied, these three steps are one operation from the operator's point
 * of view: trust the daemon-derived name, restart through the formal
 * single-flight path, publish through Tailscale Serve, and mint the QR after
 * the replacement gateway proves readiness.
 */
const ONE_CLICK_SETUP_STEPS = new Set<TailnetMobileStep>([
  'trust_off',
  'restart_gateway',
  'publish',
])

const RESTART_POLL_MS = 1000
const RESTART_WAIT_MS = 60_000

function pause(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms))
}

/** The card's visible error, the config.local.json overrides Fix this may
 * remove, and the error's journal report for the agent hand-off (the message
 * below is reworded, so the hand-off cannot find the report by its text). */
interface ActionFailure {
  message: string
  overrides: TailnetMobileOverride[]
  report?: ErrorReport
}

const NO_FAILURE: ActionFailure = { message: '', overrides: [] }

/** Preserve the backend's actionable overlay field list in the visible error,
 * and the overrides the card can offer to remove.
 *
 * `ApiError.body` is intentionally available for call sites that need more
 * than the generic human message. Keep this structural rather than
 * `instanceof ApiError`: component tests mock the API module, and the useful
 * contract here is simply status + raw body.
 */
function setupFailure(err: Error): ActionFailure {
  const plain = { message: err.message, overrides: [], report: reportForError(err) }
  const apiErr = err as Error & { status?: unknown; body?: unknown }
  if (apiErr.status !== 409 || typeof apiErr.body !== 'string') return plain
  try {
    const payload = JSON.parse(apiErr.body) as { fields?: unknown; overrides?: unknown }
    if (!Array.isArray(payload.fields)) return plain
    const fields = payload.fields.filter(
      (field): field is string => typeof field === 'string' && field.length > 0,
    )
    const overrides = Array.isArray(payload.overrides)
      ? payload.overrides.filter(
          (row): row is TailnetMobileOverride => typeof row?.field === 'string',
        )
      : []
    return {
      ...plain,
      message: fields.length > 0 ? `${err.message} (${fields.join(', ')})` : err.message,
      overrides,
    }
  } catch {
    return plain
  }
}

/** Wait for the replacement gateway rather than mistaking the old process's
 * final 200 for recovery. The old process can answer `restart_gateway` for the
 * 250 ms response-flush window; only a different step proves startup ran again.
 * Network errors are expected while the listener is between process images.
 */
async function waitForRestartedGateway(
  previousBootId: string,
  onStatus: (next: TailnetMobileData) => void,
): Promise<TailnetMobileData> {
  const deadline = Date.now() + RESTART_WAIT_MS

  while (Date.now() < deadline) {
    try {
      const next = await api.tailnetMobile()
      onStatus(next)
      if (
        next.boot_id !== previousBootId &&
        next.step !== 'trust_off' &&
        next.step !== 'restart_gateway'
      ) return next
    } catch {
      // Expected while the old listener exits and the replacement binds.
    }
    await pause(RESTART_POLL_MS)
  }

  throw new Error(i18nT('components.tailnetMobile.setup_timeout'))
}

/** Reads are guarded because `localStorage` THROWS, it does not merely return
 *  null, when storage is unavailable (Safari private browsing, a blocked
 *  third-party context). An unreadable preference must degrade to the collapsed
 *  default, never take the card down with it. */
function readInviteExpanded(): boolean {
  try {
    return window.localStorage.getItem(INVITE_EXPANDED_LS_KEY) === '1'
  } catch {
    return false
  }
}

function writeInviteExpanded(expanded: boolean): void {
  try {
    window.localStorage.setItem(INVITE_EXPANDED_LS_KEY, expanded ? '1' : '0')
  } catch {
    // A preference that cannot be stored is not worth failing a click over.
  }
}

/**
 * Overview card that walks the operator from "nothing" to "the dashboard is on
 * my phone", one step at a time.
 *
 * The card renders whatever step the backend derived and never re-derives it —
 * `_derive_step` is the single owner, so the two layers cannot disagree about
 * what a host with a name but no published serve means.
 *
 * Two behaviours are deliberate and worth keeping:
 *
 * **The QR is never minted on render.** Its payload is a live session token, so
 * it is fetched only when the operator asks for it, and it is dropped from state
 * when they dismiss it. Rendering the card must never put a credential on screen
 * (or in the query cache) by itself.
 *
 * **`published: null` is not `false`.** An undeterminable serve state arrives as
 * the `occupied` step, so the card renders the manual `serve_command` (see the
 * `occupied` branch below) instead of a publish button that would overwrite a
 * mount it could not identify.
 *
 * **Setup is one explicit mutation, even across a gateway restart.** The click
 * itself is the operator's consent to every in-scope step, so the mutation may
 * resume when the listener comes back and mint the QR. It never runs on render,
 * and it never crosses the `occupied` refusal into overwriting another Serve
 * mount.
 */
export function TailnetMobileCard() {
  const qc = useQueryClient()
  const [qr, setQr] = useState<TailnetMobileQr | null>(null)
  // Once the phone has opened the code, the code comes off screen and the card
  // says so, until the next code is made.
  const { redeemed: phoneSignedIn, error: signInCheckError } = useLinkRedeemed(qr?.url, qr?.link_window_secs ?? 300)
  // One state, so a later error never keeps an earlier one's Fix this.
  const [failure, setFailure] = useState<ActionFailure>(NO_FAILURE)
  const { confirm, confirmDialog } = useConfirm()
  const showError = (message: string) => setFailure({ message, overrides: [] })
  const [inviteExpanded, setInviteExpanded] = useState(readInviteExpanded)
  const [setupRestarting, setSetupRestarting] = useState(false)
  // The active slot's key rides the mint so the server's restricted-session
  // guard sees the REAL session, not the shared `dashboard:ui` default.
  const activeSlot = useAppSelector(s => s.chat.activeSlot)
  const mintSessionKey = activeSlot ? `dashboard:${activeSlot}` : undefined

  /** Single writer for the invite's open/closed state, so the persisted value
   *  can never drift from what is rendered. */
  const setInvite = (expanded: boolean) => {
    setInviteExpanded(expanded)
    writeInviteExpanded(expanded)
  }

  const { data, isLoading } = useQuery<TailnetMobileData>({
    queryKey: ['tailnet-mobile'],
    queryFn: () => api.tailnetMobile(),
    // Gentle: each poll costs two `tailscale` subprocess round trips
    // server-side. 30s is fast enough to notice a daemon coming up while the
    // operator is following the steps.
    refetchInterval: 30_000,
  })

  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ['tailnet-mobile'] })
    void qc.invalidateQueries({ queryKey: ['tailnet-status'] })
  }

  const unpublish = useMutation({
    mutationFn: () => api.tailnetMobileUnpublish(),
    onSuccess: (res) => {
      showError(res.ok ? '' : res.detail)
      setQr(null)
      invalidate()
    },
    onError: (err: Error) => showError(err.message),
  })

  /** Finish every gateway-owned step behind one click.
   *
   * Each transition is read back from the server rather than re-derived here.
   * That preserves `_derive_step` as the single owner of readiness and makes a
   * future gateway step fail closed: anything except `publish` or `ready` stops
   * before either exposure or credential minting.
   */
  const setup = useMutation({
    mutationFn: async (): Promise<TailnetMobileQr> => {
      if (!data) throw new Error(i18nT('components.tailnetMobile.setup_timeout'))
      let current = data
      const accept = (next: TailnetMobileData) => {
        current = next
        qc.setQueryData(['tailnet-mobile'], next)
      }

      // One atomic server-side write enables the origin, enrolls the daemon's
      // own login, and makes the QR session survive future gateway restarts.
      // It runs for the already-ready path too: that is the upgrade migration
      // for users who set up phone access before persistent sessions existed.
      const configured = await api.tailnetMobileConfigure()
      if (configured.restart_required) {
        // The query-cache snapshot can predate this click. Refresh immediately
        // before capturing the fence, otherwise the still-running OLD gateway
        // can look "new" relative to a stale boot id and we can mint the QR
        // before the replacement has loaded identity trust.
        accept(await api.tailnetMobile())
        const previousBootId = current.boot_id
        setSetupRestarting(true)
        await api.restartGateway({ keepTab: true })
        current = await waitForRestartedGateway(previousBootId, accept)
        setSetupRestarting(false)
      } else {
        // The gateway applied the saved settings before answering, so the
        // step they produced is read back rather than kept from before the click.
        accept(await api.tailnetMobile())
      }

      if (current.step === 'restart_gateway') {
        // Re-check before a disruptive action: background recovery may have
        // made the restart unnecessary since the card rendered.
        accept(await api.tailnetMobile())
        if (current.step === 'restart_gateway') {
          const previousBootId = current.boot_id
          setSetupRestarting(true)
          await api.restartGateway({ keepTab: true })
          current = await waitForRestartedGateway(previousBootId, accept)
          setSetupRestarting(false)
        }
      }

      if (current.step === 'publish') {
        const result = await api.tailnetMobilePublish()
        if (!result.ok) throw new Error(result.detail)
        accept(await api.tailnetMobile())
      }

      if (current.step !== 'ready') {
        throw new Error(
          current.detail || i18nT('components.tailnetMobile.setup_timeout'),
        )
      }

      return api.tailnetMobileQr(mintSessionKey)
    },
    onMutate: () => showError(''),
    onSuccess: (res) => {
      setQr(res)
      invalidate()
    },
    onError: (err: Error) => {
      // Declining the "work is running" confirmation stops the setup quietly.
      if (err instanceof WorkConfirmDeclined) return
      setFailure(setupFailure(err))
    },
    onSettled: () => setSetupRestarting(false),
  })

  // Fix this: remove only the confirmed keys, then retry setup, which is the
  // check that they no longer override anything.
  const clearOverrides = useMutation({
    mutationFn: (fields: string[]) => api.tailnetMobileClearOverrides(fields),
    onSuccess: () => setup.mutate(),
    onError: (err: Error) => showError(err.message),
  })

  const fixOverrides = async () => {
    const { overrides } = failure
    const confirmed = await confirm({
      title: i18nT('components.tailnetMobile.fix_overrides_title'),
      body: (
        <>
          <ul className="m-0 pl-4">
            {overrides.map((row) => (
              <li key={row.field}>
                <code className="break-all">{row.field}</code>
                <div className="text-muted">
                  <Trans
                    i18nKey="components.tailnetMobile.fix_overrides_values"
                    components={{
                      local: <code className="break-all">{JSON.stringify(row.local)}</code>,
                      applies: <code className="break-all">{JSON.stringify(row.applies)}</code>,
                    }}
                  />
                </div>
              </li>
            ))}
          </ul>
          <p className="mt-2 mb-0">{i18nT('components.tailnetMobile.fix_overrides_body')}</p>
        </>
      ),
      confirmLabel: i18nT('components.tailnetMobile.fix_overrides_confirm'),
      danger: false,
    })
    if (confirmed) clearOverrides.mutate(overrides.map((row) => row.field))
  }

  if (isLoading || !data) return null

  // Owner-only as a whole surface, enforced SERVER-side: GET /api/tailnet/mobile
  // itself refuses a non-owner, so the query above yields no data and the
  // `!data` guard already returns null. Deliberately not re-checked here — a
  // renderer-side flag would be a second, weaker copy of the same rule, and
  // it would still have shipped the hostname and peer counts over the wire.

  const step = data.step

  // `step` is TYPED as TailnetMobileStep, which is a claim about the contract and
  // not a fact about the bytes: the value arrives over HTTP, so an older gateway,
  // a partial response, or a test fixture can hand us a step this build has never
  // heard of. Indexing the literal maps below with one would yield `undefined`,
  // and rendering `undefined` as a component throws "Element type is invalid" —
  // which React escalates to the nearest error boundary, so an unrecognised step
  // in THIS optional card would blank out the whole Settings Overview page.
  // Guidance is worth having and not worth a page for, so an unknown step renders
  // nothing. Checked against STEP_ICON because every render path needs an icon.
  if (!step || !(step in STEP_ICON)) return null

  // The `install` step is a pure INVITATION: this machine has no Tailscale, so the
  // operator has expressed no interest in phone access at all. Every other step
  // follows either demonstrated intent (Tailscale is present, so they are mid-flow)
  // or a live thing to manage — those earn a card. This one does not, and a
  // permanent full-height panel advertising a product the user may never want is
  // exactly the Overview clutter that makes people stop reading the page.
  //
  // Collapsed state IS persisted, in localStorage under
  // `mc-tailnet-mobile-invite-expanded`: an operator who has decided they do not
  // want this should not have to re-decide on every page load. It stores
  // expanded-ness only, not a permanent dismissal — the row returns collapsed on a
  // fresh load, which is the cheap approximation and is called out in the PR.
  //
  // `untrusted_cli` shares the row. Tailscale is present there, but nothing this
  // card can probe changes once the operator has taken the `dashboard.url`
  // route, so a full card would stay on Overview for good after the fix it asks
  // for. Its row carries the card's own title, so opening it reads as the same
  // thing growing, and the hint says Tailscale was found, so it is not mistaken
  // for an install prompt.
  const collapsible = step === 'install' || step === 'untrusted_cli'
  const rowLabel =
    step === 'install'
      ? i18nT('components.tailnetMobile.install_teaser')
      : i18nT('components.tailnetMobile.card_title')
  if (collapsible && !inviteExpanded) {
    return (
      <Clickable
        onClick={() => {
          setInvite(true)
          // Re-probe on expand. This is what lets `install` drop the Re-check
          // button (max-two-buttons-per-row) without making an operator who just
          // installed Tailscale wait out the 30s poll: they come back, expand,
          // and the card has already re-read the daemon.
          invalidate()
        }}
        aria-label={rowLabel}
        data-setting-id="instances.phone-access"
        className="flex items-center gap-2 rounded-lg border border-border bg-card px-3.5 py-2.5 text-muted hover:text-text"
      >
        <Smartphone className="lucide-inline shrink-0" />
        <span className="text-text">{rowLabel}</span>
        <span>
          {step === 'install'
            ? i18nT('components.tailnetMobile.install_teaser_hint')
            : i18nT('components.tailnetMobile.untrusted_cli_teaser_hint')}
        </span>
        <ChevronRight className="lucide-inline ml-auto shrink-0" />
      </Clickable>
    )
  }

  const Icon = STEP_ICON[step]
  const busy =
    unpublish.isPending ||
    setup.isPending ||
    clearOverrides.isPending

  return (
    <Card data-setting-id="instances.phone-access">
      <CardTitle>
        <Smartphone className="lucide-inline" />
        {i18nT('components.tailnetMobile.card_title')}
        {step === 'ready' ? (
          <Badge variant="ok">{i18nT('components.tailnetMobile.badge_on')}</Badge>
        ) : ATTENTION_STEPS.has(step) ? (
          <Badge variant="warn">{i18nT('components.tailnetMobile.badge_attention')}</Badge>
        ) : (
          <Badge variant="muted">{i18nT('components.tailnetMobile.badge_setup')}</Badge>
        )}
      </CardTitle>

      <div className="flex items-start gap-3">
        <Icon className="lucide-inline mt-0.5 shrink-0" />
        <div className="min-w-0 flex-1">
          <div className="font-medium">{i18nT(STEP_TITLE_KEY[step])}</div>
          <p className="mt-1 text-muted">
            {/* The one body whose remedy is a setting, so it links to it. */}
            {step === 'untrusted_cli' ? (
              <Trans
                i18nKey="components.tailnetMobile.untrusted_cli_body"
                components={{ settingRef: <SettingRef configKey="dashboard.url" /> }}
              />
            ) : (
              i18nT(STEP_BODY_KEY[step])
            )}
          </p>

          {/* The publish the gateway will not run here, for the operator to run
              by hand; the body's "the command below" points at it. */}
          {step === 'untrusted_cli' && data.serve_command ? (
            <p className="mt-2 text-muted">
              <code className="select-all break-words min-w-0">{data.serve_command}</code>
            </p>
          ) : null}

          {/* Only the refused binary's path: the body already says why. */}
          {step === 'untrusted_cli' && data.refused_cli ? (
            <p className="mt-2 text-muted">
              <code className="select-all break-all min-w-0">{data.refused_cli}</code>
            </p>
          ) : null}

          {/* The daemon's own words, never rephrased — the only part that stays
              correct if Tailscale rewords its errors. Shown only where it is
              about the step being asked for (see DETAIL_STEPS). */}
          {data.detail && DETAIL_STEPS.has(step) ? (
            <p className="mt-2 text-muted">
              <code className="select-all break-all min-w-0">{data.detail}</code>
            </p>
          ) : null}

          {/* The command `occupied_body` tells the user to run. Without this the
              copy ("publish it yourself if it is safe to overwrite") is an
              instruction with no means to follow it — and `occupied` is the ONE
              state whose remedy is deliberately manual, because publishing here
              would REPLACE whatever Tailscale is already serving.

              It renders `serve_command`, the same `tailscale serve` publish the
              gateway would run (built server-side so it names the real port),
              not the `kirocrew tailnet up` shown here before — that command runs
              the very publish path that just refused, so it could never resolve
              the conflict. No copy button: `occupied` reads as a hand-run remedy
              and `max-two-buttons-per-row` counts a link styled as one.

              `break-words`, matching the `untrusted_cli` command span: a
              host:port target can overflow at 320px.

              The body states only the consequence; the two ways out sit under
              it as labelled lines. "Replace it" renders only with a command to
              run (the server sends none when it does not know its port), so the
              copy never points at a command that is not on screen. */}
          {step === 'occupied' && data.serve_command ? (
            <p className="mt-2">
              {/* Each token is kept whole so a narrow card wraps between
                  arguments, never after the `--` of a flag. The command is a
                  self-closing tag so translators never see or alter it. */}
              <Trans
                i18nKey="components.tailnetMobile.occupied_replace"
                components={{
                  cmd: (
                    <code className="select-all break-words min-w-0">
                      {data.serve_command.split(' ').map((token, i) => (
                        <Fragment key={i}>
                          {i > 0 ? ' ' : null}
                          <span className="whitespace-nowrap">{token}</span>
                        </Fragment>
                      ))}
                    </code>
                  ),
                }}
              />
            </p>
          ) : null}
          {step === 'occupied' ? (
            <p className="mt-2">
              <Trans
                i18nKey="components.tailnetMobile.occupied_keep_both"
                components={{ cmd: <code className="select-all">tailscale serve --set-path</code> }}
              />
            </p>
          ) : null}

          {step === 'ready' && data.origin ? (
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <code className="select-all break-all min-w-0">{data.origin}</code>
              <CopyBtn value={data.origin} label={i18nT('components.tailnetMobile.copy')} />
            </div>
          ) : null}

          {step === 'ready' && data.keep_awake ? (
            <p className="mt-2 text-muted">
              {i18nT('components.tailnetMobile.keep_awake_note')}
            </p>
          ) : null}

          {setupRestarting ? (
            <p className="mt-2 text-muted">
              {i18nT('components.tailnetMobile.restart_gateway_title')}
            </p>
          ) : null}

          {/* The other half of the setup, and the one this machine cannot do for
              the operator. Shown on the two steps where they are about to rely on
              a phone reaching this address: publishing succeeds and the QR renders
              on a tailnet of one, so without this the failure surfaces only as an
              unexplained "cannot connect" in the phone's browser. */}
          {(step === 'ready' || step === 'publish') && data.peer_count === 0 ? (
            <p className="mt-2 text-warn">
              {i18nT('components.tailnetMobile.no_peers')}
            </p>
          ) : (step === 'ready' || step === 'publish') && data.peers_online === 0 ? (
            <p className="mt-2 text-muted">
              {i18nT('components.tailnetMobile.peers_offline')}
            </p>
          ) : null}

          {/* ── Per-step actions ─────────────────────────────────────────── */}
          <div className="mt-3 flex flex-wrap items-center gap-2">
            {step === 'install' ? (
              <>
                <a href={data.download_url} target="_blank" rel="noopener noreferrer">
                  <Btn primary>
                    <Download className="lucide-inline" />
                    {i18nT('components.tailnetMobile.download')}
                  </Btn>
                </a>
                {/* Expanding must not be a one-way door — an operator who opened
                    this out of curiosity gets the row back, not a panel they are
                    stuck with for the rest of the session. */}
                <Btn onClick={() => setInvite(false)}>
                  {i18nT('components.tailnetMobile.hide_qr')}
                </Btn>
              </>
            ) : null}

            {step === 'untrusted_cli' ? (
              <Btn onClick={() => setInvite(false)}>
                {i18nT('components.tailnetMobile.hide_qr')}
              </Btn>
            ) : null}

            {ONE_CLICK_SETUP_STEPS.has(step) ? (
              <Btn primary disabled={busy} onClick={() => setup.mutate()}>
                <Smartphone className="lucide-inline" />
                {setup.isPending
                  ? i18nT('components.tailnetMobile.setting_up')
                  : i18nT('components.tailnetMobile.setup_action')}
              </Btn>
            ) : null}

            {step === 'ready' ? (
              <>
                <Btn primary disabled={busy} onClick={() => setup.mutate()}>
                  <QrCode className="lucide-inline" />
                  {setup.isPending
                    ? i18nT('components.tailnetMobile.setting_up')
                    : i18nT('components.tailnetMobile.setup_action')}
                </Btn>
                <Btn disabled={busy} onClick={() => unpublish.mutate()}>
                  {i18nT('components.tailnetMobile.stop')}
                </Btn>
              </>
            ) : null}

            {/* Every non-terminal step gets a refresh: the operator is going off
                to install or sign in, and coming back to a card that only
                updates on a 30s timer feels broken.

                `install` is excluded, and not for cosmetic reasons: with Download
                and Hide already in this group a third sibling breaks
                `max-two-buttons-per-row` (website/AUTOSDE.yaml, blocking), which
                counts a link-styled-as-button and explicitly rejects wrapping as
                a fix. Expanding the invite refetches instead, so returning from
                the Tailscale install still re-probes immediately rather than
                waiting out the poll. */}
            {step !== 'policy_off' &&
            step !== 'pinned' &&
            step !== 'ready' &&
            step !== 'install' ? (
              <Btn disabled={busy} onClick={invalidate}>
                <RefreshCw className="lucide-inline" />
                {i18nT('components.tailnetMobile.recheck')}
              </Btn>
            ) : null}
          </div>

          <ErrorNotice
            className="mt-2"
            message={failure.message}
            report={failure.report}
            askAgent
            actions={failure.overrides.length > 0 ? (
              <button type="button" disabled={busy} onClick={() => void fixOverrides()}>
                {i18nT('components.tailnetMobile.fix_overrides')}
              </button>
            ) : undefined}
          />
          {confirmDialog}

          {ONE_CLICK_SETUP_STEPS.has(step) ? (
            <p className="mt-2 text-muted">
              {i18nT('components.tailnetMobile.automatic_https')}
            </p>
          ) : null}

          {/* ── The QR itself ───────────────────────────────────────────── */}
          {qr && phoneSignedIn ? (
            <p role="status" className="mt-4 flex items-center gap-1 border-t border-border pt-3 text-ok">
              <Check className="lucide-inline" />
              {i18nT('components.tailnetMobile.phone_signed_in')}
            </p>
          ) : null}
          {qr && !phoneSignedIn ? (
            <div className="mt-4 border-t border-border pt-3">
              {/* Shown at its natural size, never a fixed box: the server draws
                  each module as a whole number of pixels, and squeezing the code
                  into a smaller box leaves its modules too small and soft for a
                  phone camera. pixelated keeps a high-density screen's upscale
                  sharp; max-w-full only shrinks a code wider than the card. */}
              <img
                src={qr.image}
                alt={i18nT('components.tailnetMobile.qr_alt')}
                className="block max-w-full h-auto rounded-md bg-white p-2 [image-rendering:pixelated]"
              />
              <p className="mt-2 text-warn">
                {i18nT('components.tailnetMobile.qr_warning', {
                  minutes: Math.max(1, Math.round(qr.link_window_secs / 60)),
                  hours: Math.max(1, Math.round(qr.ttl_secs / 3600)),
                })}
              </p>
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <CopyBtn
                  value={qr.url}
                  label={i18nT('components.tailnetMobile.copy_link')}
                />
                <Btn onClick={() => setQr(null)}>
                  {i18nT('components.tailnetMobile.hide_qr')}
                </Btn>
              </div>
              {/* The card would otherwise keep the code up with nothing to say
                  why it never turns into the signed-in line. */}
              <ErrorNotice
                className="mt-2"
                message={signInCheckError ? i18nT('components.tailnetMobile.sign_in_check_failed') : null}
                report={reportForError(signInCheckError)}
                askAgent
                testId="tailnet-mobile-sign-in-check-error"
              />
            </div>
          ) : null}

          {step === 'enable_magicdns' || step === 'enable_https' ? (
            <a
              className="mt-2 inline-flex items-center gap-1 text-accent"
              href="https://login.tailscale.com/admin/dns"
              target="_blank"
              rel="noopener noreferrer"
            >
              <ExternalLink className="lucide-inline" />
              {i18nT(
                step === 'enable_https'
                  ? 'components.tailnetMobile.open_https_admin'
                  : 'components.tailnetMobile.open_dns_admin',
              )}
            </a>
          ) : null}

          {step === 'approve_device' ? (
            <a
              className="mt-2 inline-flex items-center gap-1 text-accent"
              href="https://login.tailscale.com/admin/machines"
              target="_blank"
              rel="noopener noreferrer"
            >
              <ExternalLink className="lucide-inline" />
              {i18nT('components.tailnetMobile.open_machines_admin')}
            </a>
          ) : null}
        </div>
      </div>
    </Card>
  )
}
