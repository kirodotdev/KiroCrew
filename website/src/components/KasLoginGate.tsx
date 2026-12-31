import { createContext, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import {
  AlertTriangle,
  Building2,
  Check,
  Copy,
  Globe,
  IdCard,
  KeyRound,
  Link2,
  Loader2,
  RefreshCw,
  ExternalLink,
} from 'lucide-react'
import { Trans } from 'react-i18next'
import {
  type KasLoginDeviceSession,
  type KasLoginLoopbackSession,
  type KasLoginRefusal,
  type KasLoginStatus,
} from '../api/client'
import { apiErrorCode, isPermissionRefusal } from '../api/apiError'
import { isUnansweredRead } from '../api/queryClient'
import { reportForError, type ErrorReport } from '../utils/errorReport'
import {
  PANEL_CLASS,
  SCRIM_CLASS,
  SECTION_CLASS,
  ShellAside,
  type ShellAsideCopy,
} from './OnboardingChapterShell'
import GithubLogo from './icons/GithubLogo'
import { Btn } from './ui'
import { initialCompanySignIn, sameCompanyPortal } from '../utils/companySignIn'
import ErrorNotice from './ErrorNotice'
import KasProfileChoice from './KasProfileChoice'
import KasSsoRegionField from './KasSsoRegionField'
import { lazyRetry } from './lazyRetry'
import { copyToClipboard } from '../utils/clipboard'
import { safeHref } from '../utils/safeHref'
import ShownLink from './ShownLink'
import { ssoStartUrlRefusalText } from './ssoStartUrlRefusal'
import { isDeadEnd, openAuthTab, refusalReason, signInErrorText, useKasLoginFlow, type KasLoginExtra, type KasLoginFellBack } from '../hooks/useKasLogin'
import { providerLabel, type KasLoginProvider } from './kasProviderLabel'
import { useViewerIsNotOwner } from '../hooks/sharedCrew/useSharedCrew'
import googleMarkUrl from '../assets/google-mark.svg'
import awsMarkUrl from '../assets/aws-mark.svg'

import { i18nT } from '../i18n/t'
import { fmtTime } from '../i18n/format'

// After this long on the loopback wait screen the screen says the sign-in is not
// finished: the tab was closed or blocked, or the redirect cannot land.
const LOOPBACK_SLOW_HINT_MS = 30_000
// The code screen's line after a loopback attempt degraded, by why it did. A
// failed poll means the browser did come back, so its code names what went wrong;
// a timeout, a busy port and the user's own switch keep the "couldn't come back" line.
const FELL_BACK_LINE = {
  unreached: 'components.kasLogin.loopback_fell_back',
  loopback_wrong_address: 'components.kasLogin.loopback_fell_back_wrong_address',
  loopback_exchange_failed: 'components.kasLogin.loopback_fell_back_exchange_failed',
  loopback_failed: 'components.kasLogin.loopback_fell_back_failed',
  account_refused: 'components.kasLogin.account_refused_body',
} as const
// Where Kiro sends a person whose account it refused.
const KIRO_SUPPORT_URL = 'https://support.aws.amazon.com/#/contacts/kiro'
// The begin error's DOM id, so the SSO field it names can point at it.
const SSO_ERROR_ID = 'kas-sso-begin-error'
const SSO_PREFILLED_ID = 'kas-sso-start-url-prefilled'
const SSO_LOCAL_AGENT_OFF_ID = 'kas-sso-local-agent-off'


// Why a Work account's sign-in with a code did not start, or ended.
const WORK_ACCOUNT_TEXT = {
  work_account_needs_lookup: 'components.kasLogin.work_account_needs_lookup',
  invalid_external_idp: 'components.kasLogin.org_code_helper',
  organization_not_found: 'components.kasLogin.organization_not_found',
  organization_lookup_failed: 'components.kasLogin.organization_lookup_failed',
  work_account_code_not_offered: 'components.kasLogin.work_account_code_not_offered',
  work_account_code_not_enabled: 'components.kasLogin.work_account_code_not_enabled',
} as const

/** A begin refusal the SSO form fixes, said from the catalog in the user's
 *  language, or '' to show the gateway's text: that text is English, and after an
 *  AWS refusal it ends with AWS's raw answer. */
function ssoRefusalText(code: string, reason: string, codeOnly: boolean): string {
  if (code === 'work_account_code_not_offered' && codeOnly)
    return i18nT('components.kasLogin.work_account_code_not_offered_code_only')
  if (code in WORK_ACCOUNT_TEXT) return i18nT(WORK_ACCOUNT_TEXT[code as keyof typeof WORK_ACCOUNT_TEXT])
  if (code === 'invalid_region') return i18nT('components.kasLogin.sso_region_not_a_name')
  if (code === 'region_not_served') return i18nT('components.kasLogin.sso_region_not_served')
  if (code === 'organization_blocked') return i18nT('pages.chat.gatewayNotice.organization_blocked')
  if (code === 'start_url_or_region_rejected') {
    return i18nT('components.kasLogin.sso_refused_in_region')
  }
  if (code !== 'invalid_start_url') return ''
  return ssoStartUrlRefusalText(reason)
}

// Lazy: the chooser is on the dashboard's first load, and this form renders
// only after the organization choice is clicked. A chunk that fails to load
// shows its failure in the form's place, with Try Again, so the throw never
// reaches the host's boundary (the Settings card, the sign-in notice, the chat
// page) and the other sign-in choices stay usable.
// No hand-off: the lookup and region fields the form holds are unsaved.
const KasOrganizationForm = lazyRetry(() => import('./KasOrganizationForm'), {
  layout: 'block',
  title: () => i18nT('components.kasLogin.could_not_start_sign_in'),
  scope: 'kas-org-form',
  askAgent: false,
})

/**
 * Which chrome the flow renders in. `gate` is the full-screen door (scrim +
 * panel + accent aside, a sibling of KiroPrerequisiteGate); `card` is the same
 * flow embedded inside a dashboard card, where the card already supplies the
 * title and there is no room for a 3xl headline or an aside. The views below
 * read this instead of taking a prop each, so adding the embedded variant did
 * not fork six components.
 */
type Chrome = 'gate' | 'card'
const ChromeContext = createContext<Chrome>('gate')
// True when only an organisation sign-in can work (an LTS gateway with
// nobody signed in): the chooser offers Company SSO alone, already open.
const OrganisationOnlyContext = createContext(false)
/** The full-screen chooser's way out without signing in, when its caller offers one. */
const SkipContext = createContext<(() => void) | undefined>(undefined)


/** Per-chrome class choices for the recurring text roles. Gate values are the
 *  strings the full-screen views always rendered; card values scale them down
 *  to sit under a CardTitle. */
function useChrome() {
  const chrome = useContext(ChromeContext)
  const card = chrome === 'card'
  // The view headline: a page title on the gate, a section heading in a card.
  const headline = card
    ? 'text-base font-semibold tracking-tight text-text-strong'
    : 'text-3xl font-bold tracking-tight text-text-strong'
  return {
    card,
    headline,
    // The headline with its usual gap below an eyebrow.
    h1: `${card ? 'mt-1' : 'mt-2'} ${headline}`,
    // The accent eyebrow above it.
    eyebrow: card
      ? 'text-[11px] font-bold uppercase tracking-[0.14em] text-accent'
      : 'text-[12px] font-bold uppercase tracking-[0.16em] text-accent',
    // The status icon tile; smaller in a card so it does not dominate the row.
    tile: card
      ? 'flex h-8 w-8 items-center justify-center rounded-lg'
      : 'flex h-11 w-11 items-center justify-center rounded-xl',
    // Vertical rhythm between the tile and the eyebrow.
    afterTile: card ? 'mt-3' : 'mt-6',
  }
}

// Same full-screen chrome as KiroPrerequisiteGate's SetupShell: scrim + panel +
// accent aside from OnboardingChapterShell, so this gate reads as a sibling of
// the CLI setup gate rather than a look-alike. The aside copy is per-view here
// (chooser vs device wait), so it is a required prop instead of a default.
//
// In card chrome the aside has nowhere to go (the card's own title carries the
// context) and the scrim would cover the page around it, so the view renders as
// a plain region: same children, same aria-label, no door.
function ViewShell({ aside, children }: { aside: ShellAsideCopy; children: ReactNode }) {
  const { card } = useChrome()
  if (card) {
    return (
      <section aria-label={aside.ariaLabel} data-testid="kas-login-embedded">
        {children}
      </section>
    )
  }
  return (
    <main className={SCRIM_CLASS} aria-label={aside.ariaLabel}>
      <div className={PANEL_CLASS}>
        <ShellAside copy={aside} />
        <section className={SECTION_CLASS}>
          <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
            <div className="my-auto w-full px-6 py-8 sm:px-10 sm:py-10">{children}</div>
          </div>
        </section>
      </div>
    </main>
  )
}

/**
 * The device flow's verification link: the URL itself opens the issuer's page
 * in a new tab (a click is a user gesture, so a popup blocker lets it through),
 * and a separate always-visible button copies it for approval on ANOTHER device.
 */
/** A `Btn` drawn as quiet text: the code screen's Copy link and its way back. */
export const SIGN_IN_TEXT_BUTTON =
  'border-transparent bg-transparent px-1 py-0.5 text-muted hover:border-transparent hover:bg-transparent hover:text-text disabled:opacity-50'

/** The device screen's way back to the choices, as handed to a host. */
export interface SignInBack {
  onBack: () => void
  disabled: boolean
  /** The page is the person's own company's: it need not show the code, so the host doesn't say it does. */
  workAccount?: boolean
}

/**
 * Where a surface that hosts the flow puts the device screen's back control
 * (the sign-in dialog: in its header; Settings > Kiro account: above the
 * screen). `set(null)` takes it away. Without a host the device screen draws its
 * own back control. `ownsHeading`: the host also draws the screen's heading and
 * its one-line hint in its own header (Settings' centered header), so the
 * screen leaves them out; the dialog's header says "Sign in to Kiro", so there
 * the screen keeps them.
 */
export interface SignInBackSlot {
  set: (back: SignInBack | null) => void
  ownsHeading?: boolean
}
export const SignInBackContext = createContext<SignInBackSlot | null>(null)

/**
 * The code screen's line saying why a loopback attempt fell back to a code: a
 * status line for `unreached`, where nothing failed, else the shared error notice.
 */
function FellBackLine({ fellBack, className }: { fellBack?: KasLoginFellBack | false; className: string }) {
  if (fellBack === 'unreached') {
    return (
      <p className={`${className} text-[13px] leading-relaxed text-muted`} role="status" data-testid="kas-login-fell-back">
        {i18nT(FELL_BACK_LINE.unreached)}
      </p>
    )
  }
  return (
    <ErrorNotice
      className={className}
      message={fellBack ? i18nT(FELL_BACK_LINE[fellBack]) : null}
      footer={
        fellBack === 'account_refused' ? (
          <ShownLink url={KIRO_SUPPORT_URL} wrap testId="kas-login-support-link" />
        ) : undefined
      }
      noHandoffReason="a sign-in is in progress on this screen and the agent may run as the very sign-in being set up or replaced; the code below is the way on"
      testId="kas-login-fell-back"
    />
  )
}

/**
 * The device-code screen in card chrome (the sign-in dialog and Settings > Kiro
 * account): a heading and one-line hint unless the host draws them, a full-width
 * button that opens the issuer's page, the link itself in small text under it
 * (the way on when the press opens nothing), a Copy link text button, the
 * code in a box the same width, one waiting line, and a back control to the
 * choices (the host's, else its own). The code has no copy control: it is only
 * compared by eye against the issuer's page, never typed. A copy that fails
 * shows the link to select by hand.
 */
function DeviceCodeCard({
  session,
  workAccount,
  fellBack,
  busy,
  notice,
  onCancel,
}: {
  session: KasLoginDeviceSession
  /** The page is the person's own company's, and it may ask for the code to be typed. */
  workAccount: boolean
  fellBack?: KasLoginFellBack | false
  busy: boolean
  notice: string
  onCancel: () => void
}) {
  const href = safeHref(session.verification_uri_complete)
  const [copied, setCopied] = useState(false)
  const [copyFailed, setCopyFailed] = useState(false)
  const [codeCopyFailed, setCodeCopyFailed] = useState(false)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(() => () => { if (timer.current) clearTimeout(timer.current) }, [])
  const copyLink = async () => {
    // copyCode-style contract: false when both clipboard paths failed.
    if (!(await copyToClipboard(session.verification_uri_complete))) {
      setCopyFailed(true)
      return
    }
    setCopyFailed(false)
    setCopied(true)
    if (timer.current) clearTimeout(timer.current)
    timer.current = setTimeout(() => setCopied(false), 1500)
  }
  const back = useContext(SignInBackContext)
  const cancelRef = useRef(onCancel)
  cancelRef.current = onCancel
  // Layout effects: the host's header and back control change in the same
  // paint as this screen, never one frame later with the chooser's header.
  useLayoutEffect(() => {
    back?.set({ onBack: () => cancelRef.current(), disabled: busy, workAccount })
  }, [back, busy, workAccount])
  useLayoutEffect(() => () => back?.set(null), [back])
  return (
    <div className="flex w-full flex-col items-stretch text-center" data-testid="kas-login-device-code">
      {back?.ownsHeading ? null : (
        <div className="mb-4" data-testid="kas-login-code-heading">
          <h2 className="text-[15px] font-semibold text-text-strong">{i18nT('components.kasLogin.finish_in_browser')}</h2>
          {workAccount ? null : <p className="mt-1 text-[13px] text-muted">{i18nT('components.kasLogin.check_code')}</p>}
        </div>
      )}
      <FellBackLine fellBack={fellBack} className="mb-3" />
      {href ? (
        <a
          href={href}
          target="_blank"
          rel="noopener noreferrer"
          data-testid="kas-login-verification-link"
          // Opens the issuer's page, which needs no crew link: live offline.
          data-offline-local=""
          className="btn-sweep inline-flex h-11 w-full items-center justify-center rounded-lg bg-accent px-4 text-sm font-semibold text-accent-fg hover:bg-accent-hover focus-ring"
        >
          {i18nT(workAccount ? 'components.kasLogin.open_company_page' : 'components.kasLogin.open_sign_in_page')}
        </a>
      ) : null}
      <ShownLink url={session.verification_uri_complete} wrap className="mt-2" testId="kas-login-verification-url" offlineLocal />
      <Btn type="button" onClick={() => void copyLink()} className={`mx-auto mt-2 ${SIGN_IN_TEXT_BUTTON}`} data-testid="kas-login-copy-link-text" data-offline-local="">
        {copied ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
        {copied ? i18nT('components.kasLogin.copied') : i18nT('components.kasLogin.copy_link')}
      </Btn>
      {copyFailed ? (
        <ErrorNotice
          className="mt-2 text-left"
          variant="inline"
          message={i18nT('components.kasLogin.copy_link_failed', { url: session.verification_uri_complete })}
          onDismiss={() => setCopyFailed(false)}
          noHandoffReason="a sign-in is in progress in this dialog and the agent may run as the very sign-in being replaced; the value is shown to select by hand"
          testId="kas-login-copy-link-failed"
        />
      ) : null}
      {back ? null : (
        <Btn type="button" disabled={busy} onClick={onCancel} className={`mx-auto mt-1 ${SIGN_IN_TEXT_BUTTON}`} data-testid="kas-login-back-to-options">
          {i18nT('components.kasLogin.use_another_way')}
        </Btn>
      )}
      {workAccount ? (
        <p className="mt-4 text-[13px] text-text" data-testid="kas-login-company-code-body">
          {i18nT('components.kasLogin.work_account_code_body')}
        </p>
      ) : null}
      <div className="mt-4 flex h-14 w-full items-center justify-center gap-2 rounded-lg border border-border bg-bg-elevated">
        <span className="select-all font-mono text-2xl font-bold tracking-[0.2em] text-text-strong" data-testid="kas-login-user-code">
          {session.user_code}
        </span>
        {workAccount ? (
          <CopyButton value={session.user_code} label={i18nT('components.kasLogin.copy_code')} testId="kas-login-copy-code" onCopied={ok => setCodeCopyFailed(!ok)} />
        ) : null}
      </div>
      {codeCopyFailed ? (
        <ErrorNotice
          className="mt-2 text-left"
          variant="inline"
          message={i18nT('components.kasLogin.copy_code_failed')}
          onDismiss={() => setCodeCopyFailed(false)}
          noHandoffReason="a sign-in is in progress in this dialog and the agent may run as the very sign-in being replaced; the code is shown to select by hand"
        />
      ) : null}
      <p className="mt-3 flex items-center justify-center gap-2 text-[13px] text-muted" aria-live="polite" data-testid="kas-login-code-expiry">
        <Loader2 className="lucide-inline animate-spin text-accent" aria-hidden="true" />
        {i18nT('components.kasLogin.waiting_code_expires', { time: fmtTime(session.expires_at) })}
      </p>
      <ErrorNotice className="mt-4" askAgent message={notice || null} testId="kas-login-settle-error" />
    </div>
  )
}

/** A Copy button that names what it copies (its visible label) and says Copied
 *  for a moment after a copy that worked. `onCopied` hears every outcome, so the
 *  screen can say when nothing reached the clipboard. */
function CopyButton({ value, label, testId, onCopied }: {
  value: string
  label: string
  testId?: string
  onCopied?: (ok: boolean) => void
}) {
  const [copied, setCopied] = useState(false)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current)
    },
    [],
  )
  const onCopy = async () => {
    const ok = await copyToClipboard(value)
    onCopied?.(ok)
    // Both clipboard paths failed: do not announce a copy that did not happen.
    if (!ok) return
    setCopied(true)
    if (timer.current) clearTimeout(timer.current)
    timer.current = setTimeout(() => setCopied(false), 1500)
  }
  const shown = copied ? i18nT('components.kasLogin.copied') : label
  return (
    <button
      type="button"
      onClick={onCopy}
      data-testid={testId}
      // Copying needs no crew link, so it stays live in a pane that is offline.
      data-offline-local=""
      className="flex h-7 shrink-0 items-center gap-1.5 rounded-md border border-border bg-bg px-2 text-[12px] font-medium text-muted hover:bg-bg-hover hover:text-text focus-ring"
    >
      {copied ? (
        <Check className="lucide-inline text-ok" aria-hidden="true" />
      ) : (
        <Copy className="lucide-inline" aria-hidden="true" />
      )}
      {shown}
    </button>
  )
}

/** The device flow's verification link: a real link (the browser does not open
 *  by itself on every desktop, Linux included) with a labelled Copy beside it. */
function LinkField({ value, onCopied }: { value: string; onCopied: (ok: boolean) => void }) {
  // The URL comes from the issuer's response: only an http(s) URL becomes a
  // link, so no other scheme (javascript:, data:) can run on a click.
  const href = safeHref(value)
  return (
    <div className="mt-1.5 flex w-full items-center gap-2 rounded-lg border border-border bg-bg-elevated py-1.5 pl-3 pr-1.5">
      {href ? (
        <a
          href={href}
          target="_blank"
          rel="noopener noreferrer"
          data-testid="kas-login-verification-link"
          // Opens the issuer's page, which needs no crew link: live offline.
          data-offline-local=""
          className="min-w-0 flex-1 overflow-x-auto font-mono text-[13px] text-accent underline underline-offset-2 hover:text-accent-hover focus-ring"
        >
          {value}
        </a>
      ) : (
        <code className="min-w-0 flex-1 overflow-x-auto font-mono text-[13px] text-text-strong">
          {value}
        </code>
      )}
      <CopyButton value={value} label={i18nT('components.kasLogin.copy_link')} testId="kas-login-copy-link" onCopied={onCopied} />
    </div>
  )
}

/**
 * Makes `target` focusable for as long as this is mounted, and focuses it once,
 * when it mounts, only if nothing else holds focus: a re-render never moves
 * focus, and a field the person moved to keeps it. The attribute is set here,
 * not as a prop, so the container is not focusable once the content it holds
 * the place of has rendered.
 */
function FocusOnMount({ target }: { target: { current: HTMLElement | null } }) {
  useEffect(() => {
    const el = target.current
    if (!el) return
    el.setAttribute('tabindex', '-1')
    const active = document.activeElement
    if (!active || active === document.body) el.focus()
    return () => el.removeAttribute('tabindex')
  }, [target])
  return null
}

/**
 * One sign-in choice. `primary` renders the accent-filled variant — on the
 * gate only. In card chrome every choice is the outlined, shorter form and the
 * choices sit in a two-column grid: the card lives inside a Settings detail whose
 * own primary button is "Use {{name}}", and a second accent-filled button the
 * full width of the panel read as the page's main action rather than as one of
 * several equal ways to sign in.
 */
function ProviderButton({
  icon,
  label,
  primary,
  wide,
  disabled,
  onClick,
}: {
  icon: ReactNode
  label: string
  primary?: boolean
  /** Spans the whole card-chrome grid row, for a label too long for one cell. */
  wide?: boolean
  disabled?: boolean
  onClick: () => void
}) {
  const { card } = useChrome()
  const base = card
    ? 'flex min-h-9 w-full cursor-pointer items-center justify-center gap-2 rounded-lg px-3 text-[13px] transition-all focus-ring active:scale-[0.99] disabled:cursor-not-allowed disabled:opacity-40'
    : 'flex h-11 w-full cursor-pointer items-center justify-center gap-2.5 rounded-lg text-sm transition-all focus-ring active:scale-[0.99] disabled:cursor-not-allowed disabled:opacity-40'
  const variant = primary && !card
    ? 'btn-sweep border-none bg-accent font-semibold text-accent-fg hover:bg-accent-hover hover:shadow-[0_0_20px_var(--accent-glow)]'
    : 'border border-border bg-transparent font-medium text-text hover:border-border-strong hover:bg-bg-hover'
  const span = wide ? ' sm:col-span-full' : ''
  return (
    <button type="button" disabled={disabled} onClick={onClick} className={`${base} ${variant}${span}`}>
      {icon}
      {label}
    </button>
  )
}

function Chooser({
  busy,
  beginError,
  beginErrorCode,
  companyDefault,
  localAgentOffUrls = [],
  gatewayOrganisationOnly = false,
  organizationInBrowser,
  codeOnly,
  bare = false,
  beginErrorReason,
  beginErrorReport,
  onPick,
}: {
  busy: boolean
  beginError: string
  /** The begin refusal's `code`, or '' (see apiErrorCode). */
  beginErrorCode: string
  /** The gateway's default company portal (`KasLoginStatus.company_sign_in`). */
  companyDefault?: KasLoginStatus['company_sign_in']
  /** Portals whose sign-in turns the local agent off (`KasLoginStatus.local_agent_off_start_urls`). */
  localAgentOffUrls?: string[]
  /** The gateway accepts only Company SSO (`KasLoginStatus.organisation_only`). */
  gatewayOrganisationOnly?: boolean
  /** The organization (external IdP) sign-in can come back to a listener on
   *  this machine; where it cannot, it takes a code and the form asks for the
   *  organization first. */
  organizationInBrowser: boolean
  /** Kiro Crew itself takes only codes (a container, started over SSH): no browser there helps. */
  codeOnly: boolean
  bare?: boolean
  /** The begin refusal's `reason`, or '' (see refusalReason). */
  beginErrorReason: string
  /** The begin refusal's structured report, so the hand-off keeps it under a translated message. */
  beginErrorReport?: ErrorReport
  onPick: (provider: KasLoginProvider, extra?: KasLoginExtra) => void
}) {
  // The company-SSO choice expands an inline form (start URL + region) instead of
  // beginning immediately: the portal URL is per-company, so there is nothing to
  // start until the user supplies it.
  const organisationOnly = useContext(OrganisationOnlyContext) || gatewayOrganisationOnly
  const onSkip = useContext(SkipContext)
  const [ssoOpen, setSsoOpenState] = useState(organisationOnly)
  // The organization choice expands its own form (optional domain or start URL,
  // optional region). At most one of the two forms is open.
  const [orgOpen, setOrgOpenState] = useState(false)
  // An enterprise gateway accepts Company SSO only, so it offers no organization choice.
  const offerOrganization = !organisationOnly
  const [orgLookup, setOrgLookup] = useState('')
  const [orgRegion, setOrgRegion] = useState('')
  const setSsoOpen = (open: boolean) => {
    setSsoOpenState(open)
    if (open) setOrgOpenState(false)
  }
  const setOrgOpen = (open: boolean) => {
    setOrgOpenState(open)
    if (open) setSsoOpenState(false)
  }
  const orgSlot = useRef<HTMLDivElement>(null)
  const organizationChoice = (disabled: boolean, onClick: () => void) => (
    <ProviderButton
      icon={<KeyRound className="lucide-inline" />}
      label={i18nT('components.kasLogin.continue_with_organization_idp')}
      wide
      disabled={disabled}
      onClick={onClick}
    />
  )
  // Seeded from the last company sign-in that succeeded on this browser, else the
  // gateway's default portal, so a person need not look the URL up.
  const [initial] = useState(() => initialCompanySignIn(companyDefault))
  const [startUrl, setStartUrl] = useState(initial.startUrl)
  const [region, setRegion] = useState(initial.region)
  // A URL the gateway filled in says where it came from, so a person trusts it
  // enough to press Continue. The note goes once they edit the field.
  const [urlFromDefault, setUrlFromDefault] = useState(initial.fromDefault)
  const startUrlReady = startUrl.trim().length > 0
  // Said BEFORE sign-in: no local agent runs on an edition's own company sign-in.
  const localAgentOff = localAgentOffUrls.some(url => sameCompanyPortal(url, startUrl))
  // The 400s the user fixes in this form: the error names the field (both, when
  // AWS's answer names neither) and is tied to it, instead of sending them to
  // check their connection.
  const eitherBad = beginErrorCode === 'start_url_or_region_rejected'
  const startUrlBad = eitherBad || beginErrorCode === 'invalid_start_url'
  const regionBad = eitherBad || beginErrorCode === 'invalid_region' || beginErrorCode === 'region_not_served'
  const chrome = useChrome()
  return (
    <ViewShell
      aside={{
        ariaLabel: i18nT('components.kasLogin.sign_in_to_kiro'),
        panelHeadline: i18nT('components.kasLogin.aside_headline'),
        panelBody: i18nT('components.kasLogin.aside_body'),
        panelFootnote: i18nT('components.kasLogin.aside_footnote'),
      }}
    >
      {bare ? null : chrome.card ? (
        // The card's title already says "Kiro sign-in"; what the embedded
        // chooser needs is one sentence saying WHICH backend the identity is
        // for -- it sits under a switch that also lists Kiro CLI, whose own
        // kiro-cli login this sign-in never touches.
        <p className="text-[13px] leading-relaxed text-muted" data-testid="kas-login-card-intro">
          {i18nT('components.kasLogin.card_intro')}
        </p>
      ) : (
        <>
          <p className={chrome.eyebrow}>{i18nT('components.kasLogin.get_started')}</p>
          <h1 className={chrome.h1}>{i18nT('components.kasLogin.sign_in_to_kiro')}</h1>
        </>
      )}
      <div
        className={
          chrome.card
            ? bare
              ? 'grid w-full grid-cols-1 gap-2'
              : 'mt-3 grid w-full max-w-lg grid-cols-1 gap-2 sm:grid-cols-2'
            : 'mt-7 flex w-full max-w-md flex-col gap-3'
        }
      >
        {!organisationOnly && (
          <>
            <ProviderButton
              icon={bare ? <img src={googleMarkUrl} alt="" width={16} height={16} className="shrink-0" /> : <Globe className="lucide-inline" />}
              label={i18nT('components.kasLogin.continue_with_google')}
              primary
              disabled={busy}
              onClick={() => onPick('google')}
            />
            <ProviderButton
              icon={<GithubLogo size={bare ? 16 : 15} />}
              label={i18nT('components.kasLogin.continue_with_github')}
              disabled={busy}
              onClick={() => onPick('github')}
            />
            <ProviderButton
              icon={bare ? <img src={awsMarkUrl} alt="" width={16} height={16} className="shrink-0" /> : <IdCard className="lucide-inline" />}
              label={i18nT('components.kasLogin.continue_with_builder_id')}
              disabled={busy}
              onClick={() => onPick('builder_id')}
            />
            {bare ? (
              // The dialog sets company SSO apart: a work sign-in, after the personal ones.
              <div className="my-1 flex items-center gap-3 text-[12px] text-muted">
                <Trans
                  i18nKey="components.kasLogin.or_divider"
                  components={{ line: <span className="h-px flex-1 bg-border" aria-hidden="true" />, or: <span /> }}
                />
              </div>
            ) : null}
          </>
        )}
        {ssoOpen ? (
          <form
            className="rounded-lg border border-border bg-bg-elevated p-3 sm:col-span-full"
            data-testid="kas-login-sso-form"
            aria-labelledby="kas-sso-form-title"
            onSubmit={(e) => {
              e.preventDefault()
              if (!startUrlReady || busy) return
              onPick('idc', {
                start_url: startUrl.trim(),
                ...(region.trim() ? { region: region.trim() } : {}),
              })
            }}
          >
            {/* Each open form names the choice that opened it, so the
                button it replaced is not the only place that said what it is. */}
            <h2 id="kas-sso-form-title" className="mb-2 text-[13px] font-semibold text-text-strong">
              {i18nT('components.kasLogin.provider_company_sso')}
            </h2>
            <label
              className="block text-[12px] font-medium text-text-strong"
              htmlFor="kas-sso-start-url"
            >
              {i18nT('components.kasLogin.sso_start_url_label')}
              {/* type="text", not "url": the browser's URL check refuses a paste
                  without "https://" before the gateway can add it. inputMode
                  keeps the URL keyboard on touch devices. */}
              <input
                id="kas-sso-start-url"
                type="text"
                inputMode="url"
                autoCapitalize="none"
                autoCorrect="off"
                spellCheck={false}
                aria-label={i18nT('components.kasLogin.sso_start_url_label')}
                aria-invalid={startUrlBad || undefined}
                aria-describedby={
                  [urlFromDefault && SSO_PREFILLED_ID, localAgentOff && SSO_LOCAL_AGENT_OFF_ID, startUrlBad && SSO_ERROR_ID]
                    .filter(Boolean)
                    .join(' ') || undefined
                }
                autoFocus
                value={startUrl}
                onChange={(e) => {
                  setStartUrl(e.target.value)
                  setUrlFromDefault(false)
                }}
                placeholder={i18nT('components.kasLogin.sso_start_url_placeholder')}
                className="focus-ring mt-1 w-full rounded-lg border border-border bg-bg px-3 py-2 font-mono text-[13px] font-normal text-text-strong placeholder:text-muted aria-invalid:border-danger"
              />
            </label>
            {urlFromDefault && (
              <p
                id={SSO_PREFILLED_ID}
                className="mt-1 text-[12px] leading-relaxed text-muted"
                data-testid="kas-login-sso-prefilled"
              >
                {i18nT('components.kasLogin.sso_start_url_prefilled')}
              </p>
            )}
            {localAgentOff && (
              <p
                id={SSO_LOCAL_AGENT_OFF_ID}
                role="note"
                className="mt-2 rounded-md border border-warn/40 bg-warn/10 px-2 py-1.5 text-[12px] leading-relaxed text-text-strong"
                data-testid="kas-login-sso-local-agent-off"
              >
                {i18nT('components.kasLogin.sso_local_agent_off')}
              </p>
            )}
            <p className="mt-1 text-[12px] leading-relaxed text-muted">
              {i18nT('components.kasLogin.sso_helper')}
            </p>
            <KasSsoRegionField
              startUrl={startUrl}
              region={region}
              onRegion={setRegion}
              errorId={regionBad ? SSO_ERROR_ID : undefined}
            />
            <div className="mt-3 flex items-center gap-2">
              <Btn type="submit" primary disabled={!startUrlReady || busy}>
                {i18nT('components.kasLogin.sso_continue')}
              </Btn>
              {!organisationOnly && (
                <Btn type="button" disabled={busy} onClick={() => setSsoOpen(false)}>
                  {i18nT('components.kasLogin.sso_cancel')}
                </Btn>
              )}
            </div>
          </form>
        ) : (
          <ProviderButton
            icon={<Building2 className="lucide-inline" />}
            label={i18nT('components.kasLogin.continue_with_company_sso')}
            wide
            disabled={busy}
            onClick={() => setSsoOpen(true)}
          />
        )}
        {offerOrganization && orgOpen ? (
          // The slot is focusable and takes focus only while the chunk loads or
          // its failure notice shows, so focus is not left on the page when the
          // clicked choice unmounts, and the notice's Try Again is inside it.
          // Once the form renders, the slot is a plain container again and the
          // form's own autoFocus places focus.
          <div ref={orgSlot} className="outline-none sm:col-span-full">
            <KasOrganizationForm
              // While the chunk loads, the clicked choice holds its row, so the
              // rows below do not move.
              loading={
                <>
                  <FocusOnMount target={orgSlot} />
                  {organizationChoice(true, () => undefined)}
                </>
              }
              keepOnFailure={<FocusOnMount target={orgSlot} />}
              lookup={orgLookup}
              region={orgRegion}
              byCode={!organizationInBrowser || beginErrorCode === 'work_account_needs_lookup'}
              busy={busy}
              onLookup={setOrgLookup}
              onRegion={setOrgRegion}
              onSubmit={(extra) => onPick('external_idp', extra)}
              onCancel={() => setOrgOpen(false)}
            />
          </div>
        ) : offerOrganization ? (
          organizationChoice(busy, () => setOrgOpen(true))
        ) : null}
      </div>
      {/* The failure appears in place after the click (ErrorNotice is
          role="alert"), with no route change a screen reader would announce.
          The raw backend detail is the `message` (kept verbatim for bug
          reports) under the title — never suffixed onto the connection
          advice, where "Unknown provider: x" reads as a contradiction. A
          refusal the form fixes is said in the user's language instead, and
          `report` keeps the raw detail for the hand-off. */}
      {/* Hand-off decision per chrome. Gate: none -- the Company SSO start-URL
          field (the form above) is unsaved, and the gate stands between the
          user and the chat the hand-off would navigate to. Card: the chat is
          one click away and there is no draft unless the SSO form is open, so
          the agent is offered exactly when nothing would be lost. */}
      <ErrorNotice
        id={SSO_ERROR_ID}
        className={chrome.card ? 'mt-3 max-w-lg' : 'mt-4 max-w-md'}
        askAgent={chrome.card && !ssoOpen && !orgOpen}
        title={
          eitherBad
            ? i18nT('components.kasLogin.sso_start_url_or_region_invalid')
            : beginErrorCode === 'region_not_served'
              ? i18nT('components.kasLogin.sso_region_not_served_title')
              : regionBad
                ? i18nT('components.kasLogin.sso_region_invalid')
                : startUrlBad
                  ? i18nT('components.kasLogin.sso_start_url_invalid')
                  : beginErrorCode === 'proxy_unsupported'
                    ? i18nT('components.kasLogin.proxy_unsupported_title')
                    : beginErrorCode in WORK_ACCOUNT_TEXT
                      ? undefined
                      : beginErrorCode === 'organization_blocked'
                        ? i18nT('components.kasLogin.sign_in_failed')
                        : i18nT('components.kasLogin.could_not_start_sign_in')
        }
        message={ssoRefusalText(beginErrorCode, beginErrorReason, codeOnly) || beginError || null}
        report={beginErrorReport}
        testId="kas-login-begin-error"
      />
      {/* "Each option starts…" reads wrong over a single option. */}
      {!organisationOnly && !bare && (
        <p
          className={
            chrome.card
              ? 'mt-3 max-w-lg text-[12px] leading-relaxed text-muted'
              : 'mt-5 max-w-md text-[13px] leading-relaxed text-muted'
          }
        >
          {i18nT('components.kasLogin.browser_note')}
        </p>
      )}
      {onSkip && !chrome.card ? (
        <div className="mt-5">
          <Btn type="button" disabled={busy} onClick={onSkip} data-testid="kas-login-skip">
            {i18nT('components.kasLogin.skip_for_now')}
          </Btn>
        </div>
      ) : null}
    </ViewShell>
  )
}

/** Exported for its offline test. */
export function LoopbackWaiting({
  session,
  provider,
  busy,
  notice,
  onUseCode,
  onStartOver,
  onCancel,
}: {
  session: KasLoginLoopbackSession
  provider: KasLoginProvider
  /** True while a cancel is settling: every transition off this screen is disabled. */
  busy: boolean
  /** A cancel that did not settle (see settleCancel): shown, never swallowed. */
  notice: string
  onUseCode: () => void
  onStartOver: () => void
  onCancel: () => void
}) {
  // Once the redirect has had a fair chance to land, say the sign-in is not
  // finished. The tab is opened with noopener, so this page cannot see whether
  // it was closed or blocked; the listener itself keeps waiting.
  const [slow, setSlow] = useState(false)
  useEffect(() => {
    const t = window.setTimeout(() => setSlow(true), LOOPBACK_SLOW_HINT_MS)
    return () => window.clearTimeout(t)
  }, [session.login_id])
  const chrome = useChrome()
  return (
    <ViewShell
      aside={{
        ariaLabel: i18nT('components.kasLogin.loopback_waiting_title'),
        panelHeadline: i18nT('components.kasLogin.loopback_aside_headline'),
        panelBody: i18nT('components.kasLogin.loopback_aside_body'),
        panelFootnote: i18nT('components.kasLogin.loopback_aside_footnote'),
      }}
    >
      <div className={`${chrome.tile} bg-accent-subtle text-accent`}>
        <Loader2 className="lucide-inline animate-spin" />
      </div>
      <p className={`${chrome.afterTile} ${chrome.eyebrow}`}>
        {i18nT('components.kasLogin.signing_in_with', { provider: providerLabel(provider) })}
      </p>
      <h1 className={chrome.h1}>
        {i18nT('components.kasLogin.loopback_waiting_title')}
      </h1>
      <p className="mt-3 max-w-md text-sm leading-relaxed text-muted">
        {i18nT('components.kasLogin.loopback_waiting_body')}
      </p>
      {/* role="status", mounted before the notice fills it: assistive tech
          announces a live region's change, not one that arrives full, and
          should hear it once without being interrupted by it. The
          organization sign-in offers no switch to a code here, so the hint that
          promotes one is not shown for it. */}
      <div role="status">
        {slow && provider !== 'external_idp' ? (
          <div
            className="mt-4 max-w-md rounded-lg border border-border bg-bg-elevated px-3 py-2"
            data-testid="kas-login-loopback-slow"
          >
            <p className="text-[13px] leading-relaxed text-text">
              {i18nT('components.kasLogin.loopback_slow_hint')}
            </p>
            <Btn type="button" className="mt-2" disabled={busy} onClick={onStartOver}>
              <RefreshCw className="lucide-inline" />
              {i18nT('components.kasLogin.start_over')}
            </Btn>
          </div>
        ) : null}
      </div>
      {/* Hand-off per chrome: none on the gate (the chat behind it is not
          reachable); offered in the card, where the chat is a click away and a
          cancel that did not settle holds no draft. */}
      <ErrorNotice
        className="mt-4 max-w-md"
        askAgent={chrome.card}
        message={notice || null}
        testId="kas-login-settle-error"
      />
      <div className="mt-6 flex flex-wrap items-center gap-2">
        <Btn type="button" primary disabled={busy} onClick={() => openAuthTab(session.auth_url)} data-offline-local="">
          <ExternalLink className="lucide-inline" />
          {i18nT('components.kasLogin.loopback_open_again')}
        </Btn>
        {provider !== 'external_idp' ? (
          <Btn type="button" disabled={busy} onClick={onUseCode}>
            {i18nT('components.kasLogin.loopback_use_code')}
          </Btn>
        ) : null}
      </div>
      {/* The page opens on its own after an await, which a popup blocker
          refuses; the address itself stays on screen as the way on. */}
      <ShownLink url={session.auth_url} className="mt-3 max-w-md" testId="kas-login-auth-url" offlineLocal />
      <button
        type="button"
        disabled={busy}
        onClick={onCancel}
        className="mt-5 cursor-pointer text-[13px] text-muted underline-offset-2 hover:text-text hover:underline focus-ring disabled:cursor-not-allowed disabled:opacity-40"
      >
        {i18nT('components.kasLogin.use_different_sign_in')}
      </button>
    </ViewShell>
  )
}

function DeviceWaiting({
  session,
  provider,
  fellBack,
  busy,
  notice,
  onCancel,
}: {
  session: KasLoginDeviceSession
  provider: KasLoginProvider
  /** Why a loopback attempt degraded here, so the screen explains the switch. */
  fellBack?: KasLoginFellBack | false
  /** True while a cancel is settling: leaving this screen is disabled until then. */
  busy: boolean
  /** A cancel that did not settle (see settleCancel): shown, never swallowed. */
  notice: string
  onCancel: () => void
}) {
  const chrome = useChrome()
  // A copy that reached no clipboard says so here; the attempt keeps polling.
  const [copyFailed, setCopyFailed] = useState<'code' | 'link' | null>(null)
  const copied = (what: 'code' | 'link') => (ok: boolean) => setCopyFailed(ok ? null : what)
  return (
    <ViewShell
      aside={{
        ariaLabel: i18nT('components.kasLogin.enter_the_code_in_your_browser'),
        panelHeadline: i18nT('components.kasLogin.device_aside_headline'),
        panelBody: i18nT('components.kasLogin.device_aside_body'),
        panelFootnote: i18nT('components.kasLogin.device_aside_footnote'),
      }}
    >
      {chrome.card ? (
        <DeviceCodeCard session={session} workAccount={provider === 'external_idp'} fellBack={fellBack} busy={busy} notice={notice} onCancel={onCancel} />
      ) : (<>
      <div className={`${chrome.tile} bg-accent-subtle text-accent`}>
        <Link2 className="lucide-inline" />
      </div>
      {/* The mockup's "REMOTE HOST" aside eyebrow lives here as a badge: the
          shared ShellAside owns its brand lockup, and forking it for one word
          would un-share the chrome the sibling gates rely on. */}
      <p className={`${chrome.afterTile} flex items-center gap-2 ${chrome.eyebrow}`}>
        {i18nT('components.kasLogin.signing_in_with', { provider: providerLabel(provider) })}
        <span className="rounded-full bg-[var(--bg-hover)] px-2 py-[2px] text-[11px] font-semibold normal-case tracking-normal text-muted">
          {i18nT('components.kasLogin.remote_host')}
        </span>
      </p>
      <h1 className={chrome.h1}>
        {i18nT('components.kasLogin.enter_the_code_in_your_browser')}
      </h1>
      <FellBackLine fellBack={fellBack} className="mt-3 max-w-md" />
      <ol className="mt-6 w-full max-w-md list-none space-y-5">
        <li>
          <p className="flex items-center gap-2 text-[13px] font-medium text-text">
            <span className="flex h-5 w-5 items-center justify-center rounded-full bg-accent-subtle font-mono text-[11px] font-bold text-accent">
              {1}
            </span>
            {i18nT('components.kasLogin.open_this_link')}
          </p>
          <LinkField value={session.verification_uri_complete} onCopied={copied('link')} />
        </li>
        <li>
          <p className="flex items-center gap-2 text-[13px] font-medium text-text">
            <span className="flex h-5 w-5 items-center justify-center rounded-full bg-accent-subtle font-mono text-[11px] font-bold text-accent">
              {2}
            </span>
            {i18nT('components.kasLogin.enter_this_code')}
          </p>
          <div className="mt-1.5 flex items-center gap-2 rounded-lg border border-accent/60 bg-accent-subtle/40 py-3 pl-4 pr-2">
            {/* Selectable as one unit, and with its own Copy: the issuer's
                page asks for it typed, and a browser on another machine
                cannot take it from this screen any other way. */}
            <span
              className="min-w-0 flex-1 select-all text-center font-mono text-2xl font-bold tracking-[0.2em] text-text-strong"
              data-testid="kas-login-user-code"
            >
              {session.user_code}
            </span>
            <CopyButton value={session.user_code} label={i18nT('components.kasLogin.copy_code')} testId="kas-login-copy-code" onCopied={copied('code')} />
          </div>
        </li>
      </ol>
      {/* Hand-off per chrome, as the settle notice below. */}
      <ErrorNotice
        className="mt-4 max-w-md"
        askAgent={chrome.card}
        message={
          copyFailed === 'code'
            ? i18nT('components.kasLogin.copy_code_failed')
            : copyFailed === 'link'
              ? i18nT('components.kasLogin.copy_link_failed', { url: session.verification_uri_complete })
              : null
        }
        testId="kas-login-copy-error"
      />
      <p className="mt-6 flex items-center gap-2 text-[13px] text-muted" aria-live="polite">
        <Loader2 className="lucide-inline animate-spin text-accent" />
        {i18nT('components.kasLogin.waiting_for_you_to_approve')}
      </p>
      <p className="mt-2 text-[12px] text-muted" data-testid="kas-login-code-expiry">
        {i18nT('components.kasLogin.code_valid_note', { time: fmtTime(session.expires_at) })}
      </p>
      {/* Hand-off per chrome: none on the gate (the chat behind it is not
          reachable); offered in the card, where the chat is a click away and a
          cancel that did not settle holds no draft. */}
      <ErrorNotice
        className="mt-4 max-w-md"
        askAgent={chrome.card}
        message={notice || null}
        testId="kas-login-settle-error"
      />
      <button
        type="button"
        disabled={busy}
        onClick={onCancel}
        className="mt-4 text-[13px] font-medium text-accent hover:underline focus-ring disabled:cursor-not-allowed disabled:opacity-40"
      >
        {i18nT('components.kasLogin.use_different_sign_in')}
      </button>
      </>)}
    </ViewShell>
  )
}

// Terminal poll outcomes (code expired / poll failed) share one recovery shape:
// name what happened, then offer a fresh attempt with the same sign-in, and a
// smaller link back to the chooser to switch method. Detail text is shown
// verbatim when the backend sent one. An Identity Center sign-in whose Kiro
// profile could not be found gets its own plain sentence per `code`: "no
// profile" only when the lookup answered with none, never when the lookup
// itself failed. A poll the gateway never answered gets one too, since the
// browser's own text for it ("Failed to fetch") names no cause and no remedy.
/**
 * The headline for a profile lookup Kiro answered and that could not be used:
 * its request limit, a refusal (4xx), an error of its own (5xx), or a success
 * that was not a listing. '' when the failure has no answer to name, which
 * keeps the plain "Sign-in failed" screen.
 */
function lookupProblemTitle(code: string | undefined, refusal: KasLoginRefusal | undefined): string {
  if (code === 'profile_lookup_throttled') return i18nT('components.kasLogin.profile_lookup_throttled_title')
  if (code !== 'profile_lookup_failed' || !refusal) return ''
  const statusClass = Math.floor(refusal.status / 100)
  if (statusClass === 4) return i18nT('components.kasLogin.profile_lookup_refused_title')
  if (statusClass === 5) return i18nT('components.kasLogin.profile_lookup_error_title')
  if (statusClass === 2) return i18nT('components.kasLogin.profile_lookup_unreadable_title')
  return ''
}

/**
 * The status and error type of Kiro's answer, as they came: a line a person can
 * copy into a report. The same in every language, so it is not a catalog string.
 */
function refusalLine(refusal: KasLoginRefusal): string {
  const status = `HTTP ${refusal.status}`
  return refusal.type ? `${status} · ${refusal.type}` : status
}

function SignInProblem({
  expired,
  codeOnly,
  code,
  refusal,
  connectionLost,
  report,
  detail,
  busy,
  notice,
  onStartOver,
  onCancel,
}: {
  expired: boolean
  /** Kiro Crew itself takes only codes (a container, started over SSH): no browser there helps. */
  codeOnly: boolean
  code?: string
  /** What Kiro answered to a profile lookup it did not finish, when the poll says. */
  refusal?: KasLoginRefusal
  /** The poll got no answer from the gateway: it restarted, or the link dropped. */
  connectionLost: boolean
  /** The poll failure's own report, so the hand-off keeps it under a reworded sentence. */
  report?: ErrorReport
  detail: string
  /** True while the old attempt's cancel is settling: both actions are disabled. */
  busy: boolean
  /** A cancel that did not settle (see settleCancel): shown, never swallowed. */
  notice: string
  onStartOver: () => void
  onCancel: () => void
}) {
  const chrome = useChrome()
  // The coded sentence goes through ErrorNotice (alert role, hand-off), under a
  // plain "Sign-in failed" headline; expired and uncoded failures keep the
  // eyebrow-plus-headline shape. A profile lookup Kiro answered has its own
  // headline, one sentence shared by every such answer but "too many requests",
  // and inside the notice a line with the status and error type Kiro sent: the
  // browser approval worked, so "failed" would not be true.
  const answered = !expired && !connectionLost
  const lookupTitle = answered ? lookupProblemTitle(code, refusal) : ''
  // Kiro answered "too many requests": the account is fine and a later try
  // works, so the body says that and the button is a plain retry.
  const throttled = answered && code === 'profile_lookup_throttled'
  const lookupAnswer = answered && refusal && code?.startsWith('profile_lookup_') ? refusal : undefined
  const coded = expired
    ? ''
    : connectionLost
      ? i18nT('components.kasLogin.connection_lost_body')
      : code === 'no_kiro_profile'
        ? i18nT('components.kasLogin.no_kiro_profile_body')
        : code === 'device_code_sign_in_off'
        ? i18nT(codeOnly ? 'components.kasLogin.code_sign_in_off_body_code_only' : 'components.kasLogin.code_sign_in_off_body')
        : code === 'work_account_code_not_enabled'
        ? i18nT('components.kasLogin.work_account_code_not_enabled')
        : code === 'organization_blocked'
          ? i18nT('pages.chat.gatewayNotice.organization_blocked')
          : code === 'profile_lookup_throttled'
            ? i18nT('components.kasLogin.profile_lookup_throttled_body')
            : lookupTitle
              ? i18nT('components.kasLogin.profile_lookup_unfinished_body')
              : code === 'profile_lookup_failed'
                ? i18nT('components.kasLogin.profile_lookup_failed_body')
                : ''
  // The poll answered, so no request failed and the journal holds nothing for
  // this sentence. The hand-off gets what the screen shows: the poll's code,
  // the headline, and the status and type Kiro sent.
  const lookupReport: ErrorReport | undefined = lookupAnswer
    ? {
        id: 'kas-login-profile-lookup',
        at: Date.now(),
        source: 'system',
        code,
        message: coded,
        detail: [lookupTitle, refusalLine(lookupAnswer)].filter(Boolean).join('\n'),
        endpoint: '/api/kas-login/poll',
        route: window.location.pathname,
      }
    : undefined
  return (
    <ViewShell
      aside={{
        ariaLabel: i18nT('components.kasLogin.sign_in_to_kiro'),
        panelHeadline: i18nT('components.kasLogin.aside_headline'),
        panelBody: i18nT('components.kasLogin.aside_body'),
        panelFootnote: i18nT('components.kasLogin.aside_footnote'),
      }}
    >
      <div className={`${chrome.tile} bg-danger/10 text-danger-text`}>
        <AlertTriangle className="lucide-inline" />
      </div>
      {coded ? (
        <h1 className={`${chrome.afterTile} ${chrome.headline}`}>
          {lookupTitle || i18nT('components.kasLogin.sign_in_failed')}
        </h1>
      ) : (
        <>
          <p className={`${chrome.afterTile} ${chrome.eyebrow.replace('text-accent', 'text-danger')}`}>
            {expired
              ? i18nT('components.kasLogin.the_code_expired')
              : i18nT('components.kasLogin.sign_in_failed')}
          </p>
          <h1 className={chrome.h1}>
            {expired
              ? i18nT('components.kasLogin.the_code_expired_body')
              : i18nT('components.kasLogin.sign_in_failed_body')}
          </h1>
        </>
      )}
      {/* Hand-off per chrome. Gate: none -- the chat the hand-off would open
          sits behind it, and without a signed-in account there is no agent to
          hand the failure to; Start over is the remedy. Card: the dashboard
          is signed in to itself regardless of this sign-in, and the card holds
          no draft, so the agent is offered. */}
      <ErrorNotice
        className="mt-3 max-w-lg"
        askAgent={chrome.card}
        message={coded || detail || null}
        report={report ?? lookupReport}
        footer={
          lookupAnswer ? (
            <span className="font-mono text-[12px]" data-testid="kas-login-problem-refusal">
              {refusalLine(lookupAnswer)}
            </span>
          ) : undefined
        }
        testId="kas-login-problem-detail"
      />
      <ErrorNotice
        className="mt-3 max-w-lg"
        askAgent={chrome.card}
        message={notice || null}
        testId="kas-login-settle-error"
      />
      <div className="mt-6">
        <Btn type="button" primary disabled={busy} onClick={onStartOver}>
          <RefreshCw className="lucide-inline" />
          {throttled
            ? i18nT('components.kasLogin.profile_lookup_throttled_retry')
            : i18nT('components.kasLogin.start_over')}
        </Btn>
      </div>
      <button
        type="button"
        disabled={busy}
        onClick={onCancel}
        className="mt-4 text-[13px] font-medium text-accent hover:underline focus-ring disabled:cursor-not-allowed disabled:opacity-40"
      >
        {i18nT('components.kasLogin.use_different_sign_in')}
      </button>
    </ViewShell>
  )
}

/**
 * Render hooks the two chromes plug into the shared flow. The gate renders
 * `children` (the app) for both; the embedded card renders a loader and a
 * signed-in summary. Kept as props on the flow rather than branches inside it,
 * so the flow's state machine has exactly one copy.
 */
export interface KasLoginFlowSlots {
  /** While the first status read is in flight. Default: `children`. */
  renderPending?: () => ReactNode
  /**
   * When the gateway holds a credential and no re-authentication was asked
   * for. `reauth` starts the chooser over the current sign-in (a new
   * credential landing in the same slot replaces it). Default: `children`.
   */
  renderAuthenticated?: (
    status: KasLoginStatus,
    actions: { reauth: () => void; replaceWarning: boolean },
  ) => ReactNode
  /**
   * Shown under the chooser while a signed-in identity is being replaced, so
   * the user can back out of the replacement. `busy` is true while a begin is
   * in flight; the control MUST be disabled then, because backing out at that
   * moment would let the begin's success open a poll that persists the
   * replacement after the user thinks they cancelled. Only meaningful with
   * `renderAuthenticated`; the gate never re-authenticates.
   */
  renderReauthCancel?: (cancel: () => void, busy: boolean) => ReactNode
  /** Only the sign-in choices: no intro line, no browser note (the dialog's form). */
  bare?: boolean
  /** Show the choices over a stored sign-in too: a switch, or one Kiro refused. */
  startInReauth?: boolean
}

/**
 * KAS-mode sign-in gate. Replaces the "install kiro-cli and run `kiro-cli
 * login` in a terminal" prerequisite with in-product login buttons: the chooser
 * (Google / GitHub / AWS Builder ID / company SSO) starts a browser
 * authorization, and on a remote gateway — where the OAuth callback cannot
 * reach the user's browser — it switches to the device-code flow and shows the
 * code to approve. An existing user signs in from the embedded variant on
 * Settings → Kiro account (`KasLoginEmbedded`, rendered by `KiroSignInCard`).
 * This full-screen form is the LTS sign-in-only gateway's screen, and the
 * first-run hold's (`FirstRunSignInHold`), which passes `onSkip`.
 */
export default function KasLoginGate({
  children,
  organisationOnly = false,
  onSkip,
  startInReauth,
}: {
  children?: ReactNode
  /** Offer only Company SSO: an enterprise gateway accepts no other sign-in. */
  organisationOnly?: boolean
  /** Offer a Skip under the chooser, which calls this instead of signing in. */
  onSkip?: () => void
  /** Show the choices over a stored sign-in too: one that has lapsed. */
  startInReauth?: boolean
}) {
  return (
    <ChromeContext.Provider value="gate">
      <OrganisationOnlyContext.Provider value={organisationOnly}>
        <SkipContext.Provider value={onSkip}>
          <KasLoginFlow startInReauth={startInReauth}>{children}</KasLoginFlow>
        </SkipContext.Provider>
      </OrganisationOnlyContext.Provider>
    </ChromeContext.Provider>
  )
}

/**
 * The same flow embedded in a dashboard card: no scrim, compact headings, and
 * instead of rendering the app when signed in it renders a token-free summary
 * of the identity (with sign-out and sign-in-again). `renderAuthenticated` is
 * required here because a card has no "app" to fall through to.
 */
export function KasLoginEmbedded(props: Required<Pick<KasLoginFlowSlots, 'renderAuthenticated'>> & KasLoginFlowSlots) {
  return (
    <ChromeContext.Provider value="card">
      <KasLoginFlow {...props} />
    </ChromeContext.Provider>
  )
}

/** The line a card shows in place of the sign-in choices to someone who may not use them. */
export function SignInOwnerOnly({ text, className = 'm-0' }: { text: string; className?: string }) {
  return (
    <p className={`${className} text-[13px] leading-relaxed text-muted`} data-testid="kas-login-owner-only">
      {text}
    </p>
  )
}

function KasLoginFlow({
  children,
  renderPending,
  renderAuthenticated,
  renderReauthCancel,
  bare,
  startInReauth,
}: { children?: ReactNode } & KasLoginFlowSlots) {
  const chrome = useChrome()
  const flow = useKasLoginFlow({ startInReauth })
  const { statusQuery, status, session, pollQuery, settling, settleError } = flow
  const { notOwner } = useViewerIsNotOwner()

  // Mirror KiroPrerequisiteGate: an unresolved check is UNKNOWN, never a locked
  // door — render the app rather than flashing a sign-in screen at every load.
  if (statusQuery.isPending) return <>{renderPending ? renderPending() : children}</>

  // Not the owner: the read is refused, and so is every sign-in control, so the
  // card and the dialog say whose sign-in it is instead of an error to retry.
  if (!status && chrome.card && isPermissionRefusal(statusQuery.error)) {
    return <SignInOwnerOnly text={i18nT('components.kasLogin.owner_only')} />
  }

  if (!status) {
    return (
      <ViewShell
        aside={{
          ariaLabel: i18nT('components.kasLogin.sign_in_to_kiro'),
          panelHeadline: i18nT('components.kasLogin.aside_headline'),
          panelBody: i18nT('components.kasLogin.aside_body'),
          panelFootnote: i18nT('components.kasLogin.aside_footnote'),
        }}
      >
        <div className={`${chrome.tile} bg-danger/10 text-danger-text`}>
          <AlertTriangle className="lucide-inline" />
        </div>
        <h1 className={`${chrome.afterTile} ${chrome.headline}`}>
          {i18nT('components.kasLogin.sign_in_status_unavailable')}
        </h1>
        {/* Hand-off per chrome. Gate: none -- it cannot tell whether anyone is
            signed in, so the chat behind it (and the agent) is not reachable;
            Check again is the remedy. Card: the dashboard's own agent is
            reachable whatever this status read says, and a failed status read
            (a vault it cannot open) is exactly what `kirocrew doctor` and the
            agent diagnose. */}
        <ErrorNotice
          className="mt-3 max-w-lg"
          askAgent={chrome.card}
          message={statusQuery.error?.message || null}
          testId="kas-login-status-error"
        />
        <div className={chrome.card ? 'mt-3' : 'mt-6'}>
          <Btn
            type="button"
            disabled={statusQuery.isFetching}
            onClick={() => void statusQuery.refetch()}
          >
            <RefreshCw
              className={`lucide-inline ${statusQuery.isFetching ? 'animate-spin' : ''}`}
            />
            {i18nT('components.kasLogin.check_again')}
          </Btn>
        </div>
      </ViewShell>
    )
  }

  if (status.authenticated && !flow.reauth) {
    const unsettledLoginId = flow.unsettledLoginId
    return (
      <>
        {flow.replaceWarning ? (
          // askAgent on: nothing here is a draft, and a vault entry that could
          // not be deleted is a store/permissions fault the agent can diagnose.
          // Dismissable: once the user has signed the old account out by hand
          // the notice has done its job.
          <ErrorNotice
            className={chrome.card ? 'mb-3' : 'mb-4 max-w-lg'}
            askAgent
            title={i18nT('components.kasLogin.previous_sign_in_not_removed')}
            message={i18nT('components.kasLogin.previous_sign_in_not_removed_body')}
            onDismiss={flow.dismissReplaceWarning}
            testId="kas-login-replace-warning"
          />
        ) : null}
        {unsettledLoginId ? (
          // askAgent on, as above: nothing here is a draft, and the agent runs
          // as the account that is signed in.
          <ErrorNotice
            className={chrome.card ? 'mb-3' : 'mb-4 max-w-lg'}
            askAgent
            message={i18nT('components.kasLogin.pending_cancel_unsettled')}
            footer={
              <Btn type="button" onClick={() => flow.retryDroppedCancel(unsettledLoginId)}>
                {i18nT('components.kiroPrerequisiteGate.try_again')}
              </Btn>
            }
            onDismiss={flow.dismissUnsettled}
            testId="kas-login-cancel-unsettled"
          />
        ) : null}
        {renderAuthenticated ? renderAuthenticated(status, { reauth: flow.startReauth, replaceWarning: flow.replaceWarning }) : children}
      </>
    )
  }

  // A Shared Crew teammate: signing the Crew in is the Crew's owner's, so the
  // choices give way to the notice that says so, never offered and then refused.
  if (chrome.card && notOwner) return <SignInOwnerOnly text={i18nT('components.kasLogin.crew_owner_only')} />

  if (session) {
    const effective = pollQuery.error ? 'error' : (pollQuery.data?.status ?? 'pending')
    const terminal = effective === 'expired' || effective === 'error'
    // A loopback terminal state is handled by the hook's degradation effect (it
    // restarts on the device flow); only a failure a code would meet too — or a
    // transport error on the poll itself — is a dead end worth a problem screen.
    const loopbackDeadEnd =
      session.kind === 'loopback' &&
      terminal &&
      (pollQuery.error != null ||
        isDeadEnd(pollQuery.data?.code) ||
        session.provider === 'external_idp' ||
        pollQuery.data?.aws_choice === true)
    if ((session.kind === 'device' && terminal) || loopbackDeadEnd) {
      const detail = (pollQuery.error ? signInErrorText(pollQuery.error) : '') || pollQuery.data?.error || ''
      // "The code expired" names the device flow's code; the organization sign-in
      // in the browser has none, so its timeout reads as a failed sign-in.
      const codeExpired =
        effective === 'expired'
        && !(session.kind === 'loopback' && session.provider === 'external_idp')
        && pollQuery.data?.aws_choice !== true
      return (
        <SignInProblem
          expired={codeExpired}
          codeOnly={status.transport === 'device'}
          code={pollQuery.error ? undefined : pollQuery.data?.code}
          refusal={pollQuery.error ? undefined : pollQuery.data?.refusal}
          // A coded refusal is the gateway's own answer (its 502 when the auth
          // service is unreachable), so it keeps its text.
          connectionLost={isUnansweredRead(pollQuery.error) && !apiErrorCode(pollQuery.error)}
          report={reportForError(pollQuery.error)}
          detail={detail}
          busy={settling}
          notice={settleError}
          onStartOver={flow.startOver}
          onCancel={flow.reset}
        />
      )
    }
    if (pollQuery.data?.status === 'choose_profile') {
      return (
        <ViewShell
          aside={{
            ariaLabel: i18nT('components.kasLogin.choose_profile_title'),
            panelHeadline: i18nT('components.kasLogin.aside_headline'),
            panelBody: i18nT('components.kasLogin.aside_body'),
            panelFootnote: i18nT('components.kasLogin.aside_footnote'),
          }}
        >
          <KasProfileChoice
            profiles={pollQuery.data.profiles ?? []}
            selected={pollQuery.data.selected ?? ''}
            hidden={pollQuery.data.hidden_profiles}
            busy={pollQuery.isFetching || settling}
            notice={settleError}
            askAgent={chrome.card}
            onContinue={flow.chooseProfile}
            onCancel={flow.reset}
          />
        </ViewShell>
      )
    }
    if (session.kind === 'loopback') {
      return (
        <LoopbackWaiting
          // Keyed by attempt: a Start over gets a fresh 30 s wait, not the old notice.
          key={session.login_id}
          session={session}
          provider={session.provider}
          busy={settling}
          notice={settleError}
          onUseCode={flow.switchToCode}
          onStartOver={flow.startOver}
          onCancel={flow.reset}
        />
      )
    }
    return (
      <DeviceWaiting
        session={session}
        provider={session.provider}
        fellBack={flow.fellBack}
        busy={settling}
        notice={settleError}
        onCancel={flow.reset}
      />
    )
  }

  return (
    <>
      <Chooser
        busy={flow.beginBusy}
        beginError={flow.beginError}
        beginErrorCode={flow.beginErrorCode}
        companyDefault={status.company_sign_in}
        localAgentOffUrls={status.local_agent_off_start_urls}
        gatewayOrganisationOnly={status.organisation_only === true}
        organizationInBrowser={flow.loopbackOk}
        codeOnly={status.transport === 'device'}
        bare={bare}
        beginErrorReason={refusalReason(flow.beginDeviceError)}
        beginErrorReport={
          flow.beginDeviceError ? reportForError(flow.beginDeviceError) : undefined
        }
        onPick={flow.pick}
      />
      {/* Replacing a signed-in identity is reversible until a new credential
          lands: the stored one is untouched while the chooser is up. NOT while
          a begin is in flight, though -- its onSuccess would open a session and
          start polling after the cancel had already closed the chooser, and the
          poll would then persist the replacement nobody is watching. The card
          disables the back-out for that window (`busy`). */}
      {flow.reauth && status.authenticated && renderReauthCancel
        ? renderReauthCancel(flow.cancelReauth, flow.beginBusy)
        : null}
    </>
  )
}
