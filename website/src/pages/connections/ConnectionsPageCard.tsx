/**
 * One provider card in the Connections page's Services gallery.
 *
 * `ConnectionCard` renders a provider's header, its value prop and the action
 * row for the card's state (not connected, waiting for approval with the
 * return-address relay, needs configuration, not verified, connected, needs
 * attention), opens and fills the approval tab a consent-starting click asks
 * for, and shows the card's feedback line. `PrerequisiteTip` is the warning
 * triangle beside an action ("What a card shows inline, and what it hides behind
 * the triangle" in `docs/system-specs/modules/connections.md`).
 * `ConnectionsPage.tsx` decides each card's state and runs its actions; this
 * module never imports it.
 */
import { useContext, useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { OverlayPortal } from '../../components/overlayRoot'
import { useCopyAck } from '../../components/FilePathMenu'
import { copyToClipboard } from '../../utils/clipboard'
import { docSectionHref } from '../../utils/docsLink'
import { Trans, useTranslation } from 'react-i18next'
import { motion, useReducedMotion } from 'framer-motion'
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  CircleDashed,
  Copy,
  ExternalLink,
  KeyRound,
  Link2,
  Loader2,
  Lock,
  RotateCw,
  Settings2,
  ChevronDown,
  Unplug,
  X,
} from 'lucide-react'
import type { McpServer } from '../../types'
import type { ConnectionAppManifest, ConnectionStatus } from '../../api/client/connections'
import { fmtDate, fmtList, joinSentences } from '../../i18n/format'
import { Btn, Input } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import ProviderLogo, { PROVIDER_LOGO_SLUGS } from './ProviderLogo'
import type { ConnectionProvider } from './registry'
import { isTenantTemplated, normalizeTenant, resolveTenantUrl, tenantHostSuffix } from './registry'
import { isGoogleSlug, MCP_SERVERS_HREF } from './connectionsLinks'
import { OAuthDraftsContext } from './OAuthAppPanel'
import { Link } from 'react-router-dom'
import { settingsPath } from '../../components/settingsPath'

/** The Settings entry of the preview that turns on Crew's own sign-in
 *  (its id in `settingsRegistry.gen.ts`). */
const CREW_SIGN_IN_SETTING_ID = 'developer.mcp-sign-in-by-kiro-crew'
// The loopback pre-check lives in `utils/loopbackReturnAddress` (shared with
// the chat banner's relay affordance).
import { isValidLoopbackReturnAddress, normalizeLoopbackReturnAddress } from '../../utils/loopbackReturnAddress'
import { isElectron } from '../../lib/electron'
import { useDocumentImeLatch, useImeGuard } from '../../hooks/useImeGuard'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'
import {
  errorIndicatesProviderRejection,
  type ConnectionAction,
  type ConnectionCardState,
  type Feedback,
  type OAuthState,
} from './connectionsPageCardState'

const PROVIDER_TONES: Record<string, string> = {
  notion: 'bg-text-strong text-bg',
  github: 'bg-[#24292f] text-white',
  linear: 'bg-[#5e6ad2] text-white',
  atlassian: 'bg-[#1868db] text-white',
  stripe: 'bg-[#635bff] text-white',
  vercel: 'bg-text-strong text-bg',
}

function safeApprovalUrl(value: string): string {
  try {
    const url = new URL(value)
    return url.protocol === 'https:' || url.protocol === 'http:' ? url.toString() : ''
  } catch {
    return ''
  }
}

interface ConnectionCardProps {
  provider: ConnectionProvider
  server?: McpServer
  state: ConnectionCardState
  oauth?: OAuthState
  /** First-authorization timestamp from /api/connections/status. Preferred over
   *  server.connectedSince, which no current runtime populates. */
  connectedSince?: string
  /** Tri-state authorization verdict from /api/connections/status: true = a
   *  grant is on disk, false = CONFIRMED absent, undefined = indeterminate or
   *  not yet loaded. The card needs the raw verdict, not just the folded
   *  `state`, because two substates share `not-verified`: a confirmed absence
   *  can name itself, while an unknowable one must keep the honest hedge. */
  grantPresent?: boolean
  /** True when a Connect on this page ended `mint_grant_unproven`: grant files
   *  are on disk but failed the check, so the card states that fact. */
  grantUnproven?: boolean
  /** True while the status feed has not answered and the card shows
   *  `not-verified` only for that reason: it does not hold the card open. */
  grantPending?: boolean
  /** Other configured MCP entries backed by the SAME OAuth grant as this
   *  provider, from /api/connections/status. Non-empty only when the grant is
   *  present AND shared. Drives a proactive note so a user learns the connection
   *  is shared (and that a local disconnect/reconnect keeps the token) without
   *  having to attempt a Disconnect first. */
  grantSharedWith?: string[]
  /** True when the shared-grant census could not read every source, so an empty
   *  `grantSharedWith` is "could not confirm sole ownership", not "unshared". */
  grantSharedUnconfirmed?: boolean
  /** True while dashboard chats run on a backend that drops a pre-registered
   *  provider's `oauth` settings (KAS today). A caveat beside Connect and
   *  on the connected row; it never removes an action, because the sign-in runs
   *  on Kiro CLI and its grant is real for Kiro CLI chats. */
  backendLacksOauth?: boolean
  /** Turning MCP sign-in by Kiro Crew on would serve this card. */
  crewSignInOffered?: boolean
  /** The `needs-configuration` card is waiting for Crew's own sign-in, not for an
   *  OAuth app: its instruction and its link point at that setting. */
  needsCrewSignIn?: boolean
  /** The `needs-configuration` card whose configured entry Crew's sign-in does not
   *  serve: no Connect, no OAuth app step and no step to turn that sign-in on. */
  crewSignInNotOwned?: boolean
  /** The mint refuses this card's sign-in, grant or not (the status row's
   *  `crewMintRefused`): no Connect or Reconnect, the setup line in their place. */
  crewMintRefused?: ConnectionStatus['crewMintRefused']
  /** True on a connected row while chats run on KAS: a KAS chat signs in once
   *  when the user names the server, so the row says which word to type. */
  signInInChat?: boolean
  /** Crew holds this sign-in: Test, which runs on Kiro CLI's grant, is not offered. */
  crewHeld?: boolean
  /** Where this card's sign-in returns, from the status row; shown beside the
   *  consent actions so the user can hand it to an org admin. */
  signInRedirect?: ConnectionStatus['signInRedirect']
  /** The OAuth app the gateway generates for this card (GET
   *  /api/connections/app-manifests). While the card needs its app, the
   *  "Before you connect" tip offers to create it and to copy its manifest. */
  appManifest?: ConnectionAppManifest
  busy?: ConnectionAction
  /** The provider NAME (not slug) of whichever card currently owns the single
   *  in-flight Connections Test, or undefined when none is running. Used only
   *  to disable and explain every OTHER card's Test button -- this card's own
   *  busy==='test' already covers its own button, and a card testing itself
   *  must not disable against its own name. */
  testingProvider?: string
  feedbackSlots: ReadonlyArray<{ slug: string; value: Feedback }>
  highlighted: boolean
  /** Clicking the card's name opens its configuration in place: the actions
   *  and, for a pre-registered provider, `oauthPanel`. Undefined renders the
   *  card always open, for a product row inside the Google entry. */
  expand?: { expanded: boolean; onToggle: () => void; panelId: string }
  oauthPanel?: ReactNode
  /** Out of the current search: hidden, not unmounted, so drafts survive. */
  hidden?: boolean
  /** False while any OAuth app form on the page holds unsaved input: the
   *  error notice then offers no chat hand-off, which would navigate away. */
  handOffAllowed?: boolean
  /** The address label this install saved for a per-tenant card (status row
   *  `tenant`); the address field opens with it. */
  tenant?: string
  /** Starts the sign-in. A per-tenant card passes the address typed into its
   *  field, which the page saves before writing the entry. */
  onConnect: (tenant?: string) => Promise<unknown>
  onCancel: () => Promise<unknown>
  onDisconnect: () => Promise<unknown>
  onReconnect: () => Promise<unknown>
  onTest: () => Promise<unknown>
  onRelay: (returnAddress: string) => Promise<boolean>
}

/** v1's approved copy: each provider's description leads with what the agent
 *  can DO. The keys are literal (not built at runtime) because a key built at
 *  runtime is invisible to every static tool: the extractor does not find it
 *  and the dead-key scan reports it as referenced nowhere. A provider absent
 *  here falls back to the generic blurb. */
const VALUE_PROP_KEYS = {
  notion: 'pages.connectionsPage.value_prop_notion',
  github: 'pages.connectionsPage.value_prop_github',
  linear: 'pages.connectionsPage.value_prop_linear',
  atlassian: 'pages.connectionsPage.value_prop_atlassian',
  stripe: 'pages.connectionsPage.value_prop_stripe',
  vercel: 'pages.connectionsPage.value_prop_vercel',
  gitlab: 'pages.connectionsPage.value_prop_gitlab',
} as const

/** Localized prerequisite warnings, slug-keyed like VALUE_PROP_KEYS: the
 *  registry's `prerequisite_copy` decides WHETHER a card warns (and is the
 *  English fallback); the catalogs carry what non-English users read. */
const PREREQUISITE_KEYS = {
  gitlab: 'pages.connectionsPage.prerequisite_gitlab',
  atlassian: 'pages.connectionsPage.prerequisite_atlassian',
  github: 'pages.connectionsPage.prerequisite_github',
  asana: 'pages.connectionsPage.prerequisite_asana',
  gmail: 'pages.connectionsPage.prerequisite_gmail',
  'google-drive': 'pages.connectionsPage.prerequisite_google_drive',
  'google-calendar': 'pages.connectionsPage.prerequisite_google_calendar',
  'google-sheets': 'pages.connectionsPage.prerequisite_google_sheets',
  'google-docs': 'pages.connectionsPage.prerequisite_google_docs',
  'google-slides': 'pages.connectionsPage.prerequisite_google_slides',
  slack: 'pages.connectionsPage.prerequisite_slack',
  dynatrace: 'pages.connectionsPage.prerequisite_dynatrace',
} as const

/**
 * Amber warning icon beside a card's action for anything the user should know
 * BEFORE pressing it: a provider-side prerequisite beside Connect, the
 * one-time OAuth-app setup beside Configure. Hover or focus previews the
 * message as a small bubble; clicking the icon pins the bubble open; clicking
 * anywhere else (or Escape) dismisses it. Modeled on InfoTip: portal-rendered
 * so card overflow cannot clip it, name/description split so the icon's
 * accessible NAME stays a short phrase while the prose rides as its DESCRIPTION.
 *
 * This is the card's ONE surface for a pre-action caveat. A caveat rendered as
 * an always-visible band costs every card in the grid a row of chrome for
 * prose a user reads once, and makes rows ragged; the inline bands that remain
 * on the card report a live verdict about the CURRENT state (not verified,
 * needs attention) or carry a form (the remote return-address relay) -- copy
 * about what an action will do or needs is neither, and goes here.
 */
function PrerequisiteTip({ label, heading, text, redirect, link, app }: {
  label: string
  heading: string
  /** A plain string, or a `Trans` when a step links somewhere. */
  text: ReactNode
  /** The provider's OAuth app the gateway can generate: a button that opens
   *  the vendor's create page with it filled in, and one that copies it. */
  app?: { provider: string; manifest: ConnectionAppManifest; inSteps?: boolean }
  /** Where this card's sign-in returns, each value with its own copy control, so
   *  an org admin can be handed the whole address (`signInRedirect` on the
   *  status row). */
  redirect?: { caption: string; values: string[] }
  /** A docs page the caveat points at, opened in a new tab. */
  link?: { href: string; label: string }
}) {
  const [pinned, setPinned] = useState(false)
  const [hovered, setHovered] = useState(false)
  const btnRef = useRef<HTMLButtonElement>(null)
  const tipRef = useRef<HTMLDivElement>(null)
  const hoverOff = useRef<number | undefined>(undefined)
  // Set while focus leaves the bubble back to the icon, so that one focus does
  // not reopen it and the next Tab moves on past the icon.
  const leaving = useRef(false)
  const tipId = useId()
  const headingId = useId()
  const open = pinned || hovered
  // A bubble with a link or a copy control is something to operate, not just
  // read, so it is a non-modal dialog the icon's Tab moves into.
  const interactive = !!(link || redirect || app)
  // IMEs cycle candidates with Tab, so a Tab the bubble re-aims is claimed
  // first: one the IME owns keeps its composition (see useDocumentImeLatch).
  const tipImeLatch = useDocumentImeLatch(open && interactive)

  // WCAG 1.4.13 hoverable: the pointer must be able to travel from the icon
  // into the bubble, so hover-off waits a short grace instead of dismissing
  // the instant the pointer leaves the icon; entering either surface cancels it.
  const holdHover = () => {
    window.clearTimeout(hoverOff.current)
    setHovered(true)
  }
  const releaseHover = () => {
    window.clearTimeout(hoverOff.current)
    hoverOff.current = window.setTimeout(() => setHovered(false), 120)
  }
  useEffect(() => () => window.clearTimeout(hoverOff.current), [])

  const focusables = () =>
    Array.from(tipRef.current?.querySelectorAll<HTMLElement>('a[href], button') ?? [])
  const backToIcon = () => {
    leaving.current = true
    setPinned(false)
    setHovered(false)
    btnRef.current?.focus()
  }

  // Escape dismisses the open bubble through the page-wide Escape stack
  // (#25202), so one press closes the bubble and nothing under it. Gated on
  // `open`, not `pinned`: a tip opened by keyboard focus alone must still
  // dismiss on Escape (WCAG 1.4.13).
  useEscapeLayer(open, () => {
    if (tipRef.current?.contains(document.activeElement)) backToIcon()
    setPinned(false)
    setHovered(false)
    return 'take'
  }, ESCAPE_PRIORITY.menu)

  useEffect(() => {
    // Gated on `open`, not `pinned`: an outside click may as well clear a
    // merely-hovered tip too. A press INSIDE the bubble neither passes
    // through (the bubble is pointer-eventful, so a control hidden beneath it —
    // worst case a sibling Connect starting an unchosen OAuth flow — is never
    // the target) nor dismisses, so the steps stay drag-selectable; dismissal
    // is the icon, an outside press, Escape, or scroll.
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (btnRef.current?.contains(e.target as Node)) return
      if (tipRef.current?.contains(e.target as Node)) return
      setPinned(false)
      setHovered(false)
    }
    // The bubble is position:fixed and computed once, so scrolling the gallery
    // would detach it from its icon — dismiss instead (capture phase, so any
    // scrolling ancestor counts, not just the window). Scrolling the bubble's
    // own capped content is not a gallery scroll.
    const onScroll = (e: Event) => {
      if (tipRef.current?.contains(e.target as Node)) return
      setPinned(false)
      setHovered(false)
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('scroll', onScroll, true)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('scroll', onScroll, true)
    }
  }, [open])

  // Bottom-anchored above the icon so bubble height never matters; clamped to
  // the viewport the same way InfoTip clamps, falling below only when the icon
  // sits within bubble reach of the top edge. A bubble with controls is capped
  // to the room on the chosen side and scrolls inside that cap, so it never runs
  // off the screen; Tab into it moves focus, and so the scroll, to each control.
  // A text-only bubble has no focus stop to scroll with, so it stays uncapped.
  const pos = () => {
    if (!btnRef.current) return { top: 0, left: 0 }
    const r = btnRef.current.getBoundingClientRect()
    const tipW = 300
    let left = r.left + r.width / 2 - tipW / 2
    left = Math.max(8, Math.min(left, window.innerWidth - tipW - 8))
    const above = r.top > 132
    const room = above ? r.top - 14 : window.innerHeight - r.bottom - 14
    const cap = interactive ? { maxHeight: room } : {}
    if (above) return { bottom: window.innerHeight - r.top + 6, left, ...cap }
    return { top: r.bottom + 6, left, ...cap }
  }

  return (
    <>
      <button
        ref={btnRef}
        type="button"
        aria-label={label}
        aria-expanded={open}
        aria-describedby={open ? tipId : undefined}
        aria-controls={open && interactive ? tipId : undefined}
        onClick={e => { e.stopPropagation(); setPinned(p => !p) }}
        onKeyDown={e => {
          // The bubble renders in a portal at the end of the document, so Tab
          // would skip it: carry focus into its first control instead.
          if (e.key !== 'Tab' || e.shiftKey || !open) return
          const first = focusables()[0]
          if (!first) return
          if (!tipImeLatch.claimSyntheticKey(e)) return
          e.preventDefault()
          setPinned(true)
          first.focus()
        }}
        onMouseEnter={holdHover}
        onMouseLeave={releaseHover}
        onFocus={() => { if (leaving.current) leaving.current = false; else holdHover() }}
        onBlur={releaseHover}
        className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-warn transition-colors hover:text-warn-text hover:bg-warn-subtle"
      >
        <AlertTriangle className="h-4 w-4" aria-hidden="true" />
      </button>
      {open && <OverlayPortal>{
        /* eslint-disable-next-line jsx-a11y/no-static-element-interactions -- the role is set per render (dialog or tooltip), which the rule cannot read; the mouse listeners implement WCAG 1.4.13 "hoverable" (pointer may cross into the tooltip without it dismissing); the keyboard path is the icon's Tab into the bubble and Tab / Shift+Tab / Escape back out */
        <div
          ref={tipRef}
          id={tipId}
          role={interactive ? 'dialog' : 'tooltip'}
          aria-labelledby={interactive ? headingId : undefined}
          onMouseEnter={holdHover}
          onMouseLeave={releaseHover}
          // Focus inside the bubble (a click on a copy button, or Tab) pins it,
          // so the pointer leaving does not unmount the control that holds focus.
          onFocus={() => setPinned(true)}
          onKeyDown={e => {
            if (e.key !== 'Tab') return
            const items = focusables()
            const at = items.indexOf(document.activeElement as HTMLElement)
            // Out past either end goes back to the icon, closing the bubble.
            if ((e.shiftKey && at === 0) || (!e.shiftKey && at === items.length - 1)) {
              if (!tipImeLatch.claimSyntheticKey(e)) return
              e.preventDefault()
              backToIcon()
            }
          }}
          className={`fixed z-[9999] max-w-[300px] ${interactive ? 'overflow-y-auto' : ''} whitespace-normal rounded-lg border border-warn/30 p-2.5 text-[12px] leading-relaxed text-text`}
          style={{ ...pos(), backgroundColor: 'var(--card)', boxShadow: 'var(--shadow-lg)' }}
        >
          <span id={headingId} className="block font-medium text-text-strong">{heading}</span>
          {/* The app comes first: every later step needs its Client ID and
              Client Secret. When the text already numbers the steps (step 1
              creates the app), the buttons follow it with no line of their own. */}
          {app && !app.inSteps && <CreateAppActions provider={app.provider} manifest={app.manifest} hint />}
          {text && <span className={`${app && !app.inSteps ? 'mt-2' : 'mt-0.5'} block`}>{text}</span>}
          {app?.inSteps && <CreateAppActions provider={app.provider} manifest={app.manifest} hint={false} />}
          {redirect && (
            <>
              <span className="mt-1.5 block text-muted">{redirect.caption}</span>
              {redirect.values.map(value => <RedirectValue key={value} value={value} />)}
            </>
          )}
          {link && (
            <a href={link.href} target="_blank" rel="noopener noreferrer" className="mt-1.5 inline-flex items-center gap-1 font-medium text-accent hover:text-accent-hover">
              {link.label} <ExternalLink className="lucide-inline" aria-hidden="true" />
            </a>
          )}
        </div>
      }</OverlayPortal>}
    </>
  )
}

/** Create the provider's OAuth app from the manifest the gateway generated, or
 *  copy that manifest. The create link opens the vendor's page in a new tab,
 *  and only an https link is offered. The copy acknowledgment and its refusal
 *  work as `RedirectValue`'s do. */
function CreateAppActions({ provider, manifest, hint }: { provider: string; manifest: ConnectionAppManifest; hint: boolean }) {
  const { t } = useTranslation()
  const [failed, setFailed] = useState(false)
  const copyRef = useRef<HTMLButtonElement>(null)
  const { copyStatus, copyPath } = useCopyAck(manifest.manifest, async () => {
    const ok = await copyToClipboard(manifest.manifest)
    setFailed(!ok)
    return ok
  })
  const copied = copyStatus === 'copied'
  const createUrl = manifest.create_url.startsWith('https://') ? manifest.create_url : ''
  return (
    <>
      {hint && <span className="mt-0.5 block">{t('pages.connectionsPage.create_app_hint', { provider })}</span>}
      <span className="mt-1.5 flex flex-wrap items-center gap-2">
        {createUrl && (
          <a
            href={createUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 rounded-md bg-accent px-2 py-1 text-[11px] font-medium text-accent-fg hover:opacity-90"
          >
            {t('pages.connectionsPage.create_provider_app', { provider })} <ExternalLink className="lucide-inline" aria-hidden="true" />
          </a>
        )}
        <button
          ref={copyRef}
          type="button"
          onClick={() => void copyPath()}
          className="inline-flex items-center gap-1 rounded-md border border-border px-2 py-1 text-[11px] text-text hover:bg-bg-hover hover:text-text-strong"
        >
          {copied ? <Check className="h-3.5 w-3.5 text-ok" aria-hidden="true" /> : <Copy className="h-3.5 w-3.5" aria-hidden="true" />}
          <span aria-live="polite">{copied ? t('pages.connectionsPage.app_manifest_copied') : t('pages.connectionsPage.copy_app_manifest')}</span>
        </button>
      </span>
      {failed && (
        <ErrorNotice
          variant="inline"
          message={t('pages.connectionsPage.app_manifest_copy_failed')}
          askAgent={false}
          onDismiss={() => { copyRef.current?.focus(); setFailed(false) }}
          className="mt-0.5"
        />
      )}
    </>
  )
}

/** One redirect address with a button that copies exactly that value. The
 *  confirmation is a text swap with no animation, so it reads the same with
 *  reduced motion, and it is announced through a polite live region. A copy the
 *  browser refuses says so and asks the user to select the text instead; it
 *  offers no agent hand-off, which would navigate to chat and drop a return
 *  address typed on a waiting card. */
function RedirectValue({ value }: { value: string }) {
  const { t } = useTranslation()
  // A refusal stays on screen until a later copy succeeds or the user dismisses
  // it, not only for the acknowledgment's moment. It is set from each attempt's
  // own result, so a repeated failure shows again after a dismiss.
  const [failed, setFailed] = useState(false)
  const copyRef = useRef<HTMLButtonElement>(null)
  // The shared acknowledgment: `copied` / `failed`, reset after a moment.
  const { copyStatus, copyPath } = useCopyAck(value, async () => {
    const ok = await copyToClipboard(value)
    setFailed(!ok)
    return ok
  })
  const copied = copyStatus === 'copied'
  return (
    <>
      <span className="mt-0.5 flex items-start gap-1.5">
        <code className="min-w-0 flex-1 select-all break-all font-mono text-[11px] text-text-strong">{value}</code>
        <button
          ref={copyRef}
          type="button"
          onClick={() => void copyPath()}
          aria-label={t('pages.connectionsPage.copy_redirect_address', { address: value })}
          className="inline-flex shrink-0 items-center gap-1 rounded px-1 py-0.5 text-[11px] text-text hover:bg-bg-hover hover:text-text-strong"
        >
          {copied ? <Check className="h-3.5 w-3.5 text-ok" aria-hidden="true" /> : <Copy className="h-3.5 w-3.5" aria-hidden="true" />}
          <span aria-live="polite">{copied ? t('pages.connectionsPage.redirect_address_copied') : ''}</span>
        </button>
      </span>
      {failed && (
        <ErrorNotice
          variant="inline"
          message={t('pages.connectionsPage.redirect_address_copy_failed')}
          askAgent={false}
          // Focus goes back to this address's copy button, not the page body,
          // so the bubble keeps its keyboard path (Tab, Escape) after dismissal.
          onDismiss={() => { copyRef.current?.focus(); setFailed(false) }}
          className="mt-0.5"
        />
      )}
    </>
  )
}

/** A card's status label, also shown on the closed Google entry. */
function ConnectionStateBadge({ state, managedInMcpServers = false }: { state: ConnectionCardState; managedInMcpServers?: boolean }) {
  const { t } = useTranslation()
  const stateMeta: Record<ConnectionCardState, { label: string; icon: ReactNode; tone: string }> = {
    'not-connected': {
      label: t('pages.connectionsPage.not_connected'),
      icon: <Link2 className="w-3.5 h-3.5" aria-hidden="true" />,
      tone: 'bg-bg-hover text-muted',
    },
    'waiting-for-approval': {
      label: t('pages.connectionsPage.waiting_for_approval'),
      icon: <CircleDashed className="w-3.5 h-3.5 animate-spin motion-reduce:animate-none" aria-hidden="true" />,
      tone: 'bg-warn-subtle text-warn-text',
    },
    connected: {
      label: t('pages.connectionsPage.connected'),
      icon: <CheckCircle2 className="w-3.5 h-3.5" aria-hidden="true" />,
      tone: 'bg-ok-subtle text-ok-text',
    },
    // Warn tone, not the error tone: an unverifiable state is not a failure. The
    // icon is static on purpose — a spinner would claim a grant is in flight
    // when nothing is pending.
    'not-verified': {
      label: t('pages.connectionsPage.not_verified'),
      icon: <KeyRound className="w-3.5 h-3.5" aria-hidden="true" />,
      tone: 'bg-warn-subtle text-warn-text',
    },
    'needs-attention': {
      label: t('pages.connectionsPage.needs_attention'),
      icon: <AlertTriangle className="w-3.5 h-3.5" aria-hidden="true" />,
      tone: 'bg-danger-subtle text-danger-text',
    },
    // Muted, not warn: nothing is wrong with the provider, a step is missing on
    // OUR side. The lock says "this needs a key" without alarming a user who
    // cannot act on it (only the owner can configure).
    'needs-configuration': {
      label: t('pages.connectionsPage.needs_configuration'),
      icon: <Lock className="w-3.5 h-3.5" aria-hidden="true" />,
      tone: 'bg-bg-hover text-muted',
    },
  }
  // An entry Crew's sign-in does not own has nothing left to configure here, so
  // it keeps the muted tone but says where the entry is managed instead.
  const meta = managedInMcpServers && state === 'needs-configuration'
    ? { ...stateMeta[state], label: t('pages.connectionsPage.managed_in_mcp_servers'), icon: <Settings2 className="w-3.5 h-3.5" aria-hidden="true" /> }
    : stateMeta[state]
  return (
    <span className={`inline-flex shrink-0 items-center gap-1 text-[11px] font-medium ${meta.tone}`}>
      {meta.icon}
      {meta.label}
    </span>
  )
}

/** The card slides to where the grid puts it once it opens or closes. */
export const CARD_LAYOUT_TRANSITION = { duration: 0.2, ease: 'easeOut' } as const

function ConnectionCard({
  provider,
  server,
  state,
  oauth,
  connectedSince,
  grantPresent,
  grantUnproven = false,
  grantPending = false,
  grantSharedWith,
  grantSharedUnconfirmed,
  backendLacksOauth = false,
  crewSignInOffered = false,
  needsCrewSignIn = false,
  crewSignInNotOwned = false,
  crewMintRefused,
  signInInChat = false,
  crewHeld = false,
  signInRedirect,
  appManifest,
  busy,
  testingProvider,
  feedbackSlots,
  highlighted,
  expand,
  oauthPanel,
  hidden = false,
  handOffAllowed = true,
  tenant,
  onConnect,
  onCancel,
  onDisconnect,
  onReconnect,
  onTest,
  onRelay,
}: ConnectionCardProps) {
  const ime = useImeGuard()
  const { t } = useTranslation()
  const [returnAddress, setReturnAddress] = useState('')
  const [invalidReturnAddress, setInvalidReturnAddress] = useState(false)
  // A per-tenant card's address field: what the user typed, the label it names
  // and the address Connect will use. The backend re-checks the same rules.
  const tenantSuffix = isTenantTemplated(provider) ? tenantHostSuffix(provider) : undefined
  const [tenantInput, setTenantInput] = useState(tenant ?? '')
  const tenantLabel = tenantSuffix ? normalizeTenant(provider, tenantInput) : undefined
  const tenantUrl = tenantLabel ? resolveTenantUrl(provider, tenantLabel) : undefined
  const tenantInvalid = !!tenantSuffix && tenantInput.trim() !== '' && !tenantLabel
  // The saved label arrives with the status feed, after the first render, and can
  // change later (another tab saved a new address). An untouched field follows it;
  // once the user types, their edit is kept.
  const tenantEditedRef = useRef(false)
  useEffect(() => {
    if (!tenantEditedRef.current) setTenantInput(tenant ?? '')
  }, [tenant])
  // An address typed but not yet used holds the page's chat hand-off, like an
  // unsaved OAuth app form: the hand-off unmounts Connections and would drop it.
  const reportDraft = useContext(OAuthDraftsContext)
  const tenantDraftKey = `tenant:${provider.slug}`
  const tenantDirty = !!tenantSuffix && state === 'not-connected'
    && (tenantLabel ?? tenantInput.trim()) !== (tenant ?? '')
  useEffect(() => {
    reportDraft(tenantDraftKey, tenantDirty)
    return () => reportDraft(tenantDraftKey, false)
  }, [reportDraft, tenantDraftKey, tenantDirty])
  const approvalUrl = safeApprovalUrl(oauth?.oauthUrl || '')

  // Focus handoff across the one state change a press on THIS card causes that
  // unmounts its own button: Connect/Reconnect start the mint, which moves the
  // card to `waiting-for-approval` immediately, so the pressed button vanishes
  // and the browser drops focus to the page body, stranding a keyboard user
  // mid-task. `pendingWaitingFocusRef` records that a press asked for the move;
  // the effect honours it ONCE on arrival into waiting-for-approval, and only
  // while focus is still on the body (a user who clicked elsewhere meanwhile
  // keeps it). The card instance persists across the transition -- it is keyed by
  // provider slug in ConnectionsPage.tsx -- so only the inner state blocks
  // remount, which is what lets this ref survive to the effect.
  const pendingWaitingFocusRef = useRef(false)
  const waitingPrimaryRef = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    if (!pendingWaitingFocusRef.current) return
    if (state !== 'waiting-for-approval') return
    // Wait until Cancel is actually focusable before consuming the handoff. The
    // card renders waiting-for-approval the moment `locallyWaiting` is set, which
    // is BEFORE the mint's `busy` clears (it clears only after the awaited
    // refetch). While `busy` is set, Cancel is natively `disabled={!!busy}`, so a
    // `.focus()` then is a no-op -- and consuming the flag here would strand the
    // user, since nothing retries. `busy` is in the deps so the effect re-runs
    // and lands the focus once it clears.
    if (busy) return
    pendingWaitingFocusRef.current = false
    // Only reclaim focus the unmount dropped. A focused element that unmounts
    // leaves the browser focusing document.body; any other active element means
    // the user moved on, and moving it back would be the worse surprise.
    if (document.activeElement !== null && document.activeElement !== document.body) return
    waitingPrimaryRef.current?.focus()
  }, [state, busy])

  // The approval tab is opened by the CLICK and filled later, which is the only
  // ordering the browser allows. POST /api/connections/mint answers as soon as
  // the mint is SCHEDULED -- the URL does not exist yet and the card polls for it
  // -- so a window.open() that waited for the URL would fire outside the click's
  // user-activation window and be blocked as a popup. That holds on the warm path
  // too: a preminted URL still surfaces on the next poll, not inside the click.
  // So the click opens a blank tab and this ref holds it until there is somewhere
  // to send it.
  const approvalTabRef = useRef<Window | null>(null)
  // Whether the attempt whose URL is arriving was STARTED FROM THIS CARD's buttons.
  // The desktop path's equivalent of `approvalTabRef`'s ownership discipline: the
  // browser path can only fill a tab its own click opened, so a URL this card did
  // not ask for reaches the fallback link and nothing else. The desktop path has
  // no tab to stand in for that ownership, and `approvalUrl` alone does NOT carry
  // it -- a chat `mcp_oauth` banner (external MCP content, no click of ours) folds
  // into the same value through `latestOAuthByServer` -> `effectiveOAuth`, so an
  // ungated hand-off would launch the OS browser at a provider consent page the
  // user never initiated, and again on every return to the page while the banner
  // lives. Only `startMint` sets this, so only Connect / Authorize / Reconnect can
  // auto-open.
  const startedFromThisCardRef = useRef(false)
  // The URL already handed to the desktop shell, so an effect that runs twice for
  // one delivery (StrictMode's double invoke) opens the browser once. State cannot
  // carry this: both invocations run inside the same commit, before any re-render.
  const browserHandoffRef = useRef('')
  // Tri-state, not a boolean, because "no tab" and "a tab the browser refused"
  // must read differently and `oauth.minted` cannot tell them apart: it stays
  // false for the whole poll window, so a boolean gated on it let a blocked-popup
  // user read "finish approving in your browser" about a tab they never got --
  // the exact claim this change exists to stop making.
  //   none     -- this attempt was not started from this card's Connect button
  //   open     -- the click opened a tab and it is waiting for a URL
  //   refused  -- the click asked for a tab and the browser said no
  //   external -- the URL went to the OS default browser (desktop shell only)
  const [clickTab, setClickTab] = useState<'none' | 'open' | 'refused' | 'external'>('none')

  const closeQuietly = (win: Window): boolean => {
    try {
      win.close()
      return true
    } catch {
      return false
    }
  }

  // A granted tab would otherwise sit on a bare about:blank for the whole poll
  // interval, which reads as a misfire on the page's core action. The document is
  // same-origin by construction -- this component just created it -- so it can be
  // written directly, and it is written as TEXT rather than markup so a
  // translated string can never become nodes. No colours are set: `color-scheme`
  // lets the browser pick, so the holding page cannot clash with a light or dark
  // theme the way a hardcoded background would.
  const describeApprovalTab = (tab: Window) => {
    const body = tab.document.body
    if (!body) return
    const label = t('pages.connectionsPage.connecting')
    tab.document.title = label
    body.setAttribute(
      'style',
      'margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;'
      + 'color-scheme:light dark;font:14px system-ui,-apple-system,sans-serif',
    )
    body.textContent = label
  }

  // Takes the action that STARTS a mint, not the Connect button specifically:
  // Authorize and Reconnect run the identical mint-and-poll path through
  // `onReconnect`, so wiring the tab to one button left the other two opening
  // nothing and — because their clicks left `clickTab` at `none` — still reading
  // the "finish approving in your browser" claim about a page that never opened.
  // The tab belongs to the moment a mint attempt starts, whichever button starts
  // it.
  const startMint = async (begin: () => Promise<unknown>) => {
    // Claimed for BOTH hosts before either branch: this is the only place a mint
    // attempt starts from this card, so it is the only honest place to record that
    // a URL arriving later is one we asked for.
    startedFromThisCardRef.current = true
    // The mint moves the card to `waiting-for-approval`, unmounting whichever
    // button (Connect, Reconnect) started it; hand focus to that state's Cancel.
    pendingWaitingFocusRef.current = true
    // The desktop shell asks for no tab. Every window.open there is arbitrated by
    // the main process (electron/external-scheme.js): a blank target cannot be
    // parsed as a URL, so it is denied, the call returns null, and a browser-only
    // reading of that null degrades the card to the fallback link as its ONLY
    // route -- which is what made Connect a dead end in the app. Consent also
    // belongs in the user's real browser, where their provider sessions live, so
    // this path waits for the URL and hands it to the OS below.
    if (!isElectron) {
      let tab: Window | null = null
      try {
        // `noopener` is deliberately NOT passed: it makes window.open return null,
        // and the handle IS the feature here. The reverse-tabnabbing reference it
        // would have removed is severed on the next line instead, while the tab is
        // still the same-origin blank document this call just created.
        tab = window.open('', '_blank')
        if (tab) tab.opener = null
      } catch {
        // A browser that refuses the tab outright is the same case as a blocked
        // popup, and the fallback link below is the way in.
        tab = null
      }
      if (tab) describeApprovalTab(tab)
      approvalTabRef.current = tab
      setClickTab(tab ? 'open' : 'refused')
    }
    // No reclaim branch here on purpose: a rejected mint ends the attempt without
    // a URL, which the invariant effect below already recognises. One reclaimer
    // rather than one per dead end.
    await begin()
  }

  // Hand the URL to the tab the click opened. Declared BEFORE the reclaim effect
  // so that a render which both delivers a URL and moves the card runs delivery
  // first and leaves the reclaimer nothing to find. Keyed on the URL alone
  // because it arrives once per attempt; a tab the user closed meanwhile is
  // dropped rather than reopened, since re-opening a window someone deliberately
  // closed is not ours to do -- the link below remains the way back.
  useEffect(() => {
    if (!approvalUrl) return
    if (isElectron) {
      // Nothing to open for a URL this card did not ask for. The browser path
      // expresses the same rule one line below by finding no tab of its own and
      // leaving the link as the way in ("a tab the user closed meanwhile is
      // dropped rather than reopened"); a banner-delivered URL gets exactly that
      // treatment here, and `clickTab` stays `none` so the heading claims nothing.
      if (!startedFromThisCardRef.current) return
      // Handed to the shell at ARRIVAL, not at the click. Electron's
      // setWindowOpenHandler is main-process arbitration rather than a popup
      // blocker, so it carries no user-activation requirement -- the constraint
      // that forces the browser path to pre-open a blank tab does not exist here.
      // A cross-origin https target classifies as `external`: the main process
      // calls shell.openExternal and DENIES the in-app window, so the null return
      // is this path's success shape and must never be read as a refusal. The
      // hand-off can still fail inside the OS, silently by design, which is why
      // the link below renders whenever a URL exists.
      if (browserHandoffRef.current === approvalUrl) return
      browserHandoffRef.current = approvalUrl
      try {
        window.open(approvalUrl, '_blank', 'noopener,noreferrer')
      } catch {
        // Nothing to recover: no handle was wanted and the link holds the URL.
      }
      setClickTab('external')
      return
    }
    const tab = approvalTabRef.current
    if (!tab) return
    approvalTabRef.current = null
    if (tab.closed) {
      setClickTab('refused')
      return
    }
    try {
      tab.location.href = approvalUrl
    } catch {
      // The tab is no longer ours to drive. Recoverable rather than fatal: the
      // link holds the same URL, and the heading must stop claiming a usable
      // browser page, so this lands in the same state as a refused tab.
      setClickTab('refused')
    }
  }, [approvalUrl])

  // One invariant instead of a patch per dead end. While a tab is held, the only
  // situations in which a URL can still arrive are the in-flight click itself and
  // the waiting state; ANY other resting place -- Cancel, a mint that reported
  // failed or expired, a mint request that was rejected outright -- means no URL
  // is coming, so the blank tab is taken back instead of left for the user to
  // close. Reclaiming also clears the ref, which is the half that matters beyond
  // tidiness: a stale ref meant the next Connect click overwrote it and orphaned
  // the first tab permanently.
  //
  // The clickTab reset sits ABOVE the ref guard deliberately. Delivery clears the
  // ref, so guarding on it first left `clickTab` at `open` forever after a
  // SUCCESSFUL connect -- and a later minted flow on the same card then re-made
  // the exact claim this predicate exists to prevent, about a tab navigated away
  // long before. A click's outcome must not outlive its attempt.
  useEffect(() => {
    if (busy === 'connect') return
    if (state === 'waiting-for-approval') return
    setClickTab('none')
    // Released with the attempt, exactly like the tri-state above: ownership must
    // not outlive the attempt that earned it (a later banner would inherit it), and
    // a later click hands its URL over again even when the mint reproduces the same
    // URL.
    startedFromThisCardRef.current = false
    browserHandoffRef.current = ''
    const orphan = approvalTabRef.current
    if (!orphan) return
    approvalTabRef.current = null
    if (!orphan.closed) closeQuietly(orphan)
  }, [busy, state])

  // Unmounting mid-flight (a search filter, a tab switch) would otherwise leave a
  // blank tab nothing can ever fill, because the component that would deliver the
  // URL is gone. Safe to close unconditionally here: the ref is non-null ONLY
  // while the tab is still blank -- delivery clears it -- so this can never close
  // a consent page the user is working in.
  useEffect(() => () => {
    const held = approvalTabRef.current
    approvalTabRef.current = null
    if (held && !held.closed) closeQuietly(held)
  }, [])
  // Asked of the module rather than of the element. `<ProviderLogo …/>` is always
  // a truthy JSX element even for a slug it ships no mark for -- the component
  // returns null when RENDERED, which `??` below cannot observe -- so building the
  // element unconditionally made the lettered fallback unreachable and any
  // provider without art rendered an empty gap where its mark should be. GitLab
  // was exactly that: the art inventory covers GitHub, which the launch set holds
  // back, and not GitLab, which it includes.
  const logo = PROVIDER_LOGO_SLUGS.includes(provider.slug)
    ? <ProviderLogo slug={provider.slug} />
    : null
  // `official_mcp_server` used to be a subtitle line under the name; the brand
  // mark now carries provenance visually, so keep the assurance as the card's
  // accessible/hover description instead of a third row of chrome.
  const provenance = t('pages.connectionsPage.official_mcp_server')
  const valueProp = provider.slug in VALUE_PROP_KEYS
    ? t(VALUE_PROP_KEYS[provider.slug as keyof typeof VALUE_PROP_KEYS])
    : t('pages.connectionsPage.service_value_prop', { provider: provider.name })
  // One shared element so EVERY consent-initiating action (Connect, Authorize,
  // Reconnect) carries the provider-side prerequisite — a GitLab whose Duo is
  // off fails identically whichever button started the OAuth flow. A Google
  // product row skips it: the Google entry states that step once, as one tip
  // beside its own action, instead of a triangle beside each of six Connects.
  const providerPrerequisite = provider.prerequisite_copy && !isGoogleSlug(provider.slug)
    ? provider.slug in PREREQUISITE_KEYS
      ? t(PREREQUISITE_KEYS[provider.slug as keyof typeof PREREQUISITE_KEYS], {
          defaultValue: provider.prerequisite_copy,
        })
      : provider.prerequisite_copy
    : ''
  // The backend caveat joins the provider's own prerequisite in the ONE tip
  // beside the action, never a second triangle: it says only what is known (the
  // chat harness drops the settings), not that the sign-in fails.
  const backendCaveat = backendLacksOauth ? t('pages.connectionsPage.backend_oauth_caveat', { provider: provider.name }) : ''
  // Not connected means this card has no entry, so a present grant belongs to
  // another holder (for example, a user's own agent spec): say why.
  const storedSignIn = state === 'not-connected' && grantPresent === true
    ? t('pages.connectionsPage.stored_sign_in_no_server', { provider: provider.name })
    : ''
  // Caveats first: they are the part a user can read without the provider's setup terms.
  const prerequisiteText = joinSentences([storedSignIn, backendCaveat, providerPrerequisite])
  const sharedGrant = (grantSharedWith && grantSharedWith.length > 0) || grantSharedUnconfirmed
  const sharedText = sharedGrant
    ? joinSentences([
        grantSharedWith && grantSharedWith.length > 0
          ? t('pages.connectionsPage.grant_shared_fact', { names: fmtList(grantSharedWith) })
          : t('pages.connectionsPage.grant_shared_fact_unconfirmed'),
        t('pages.connectionsPage.grant_shared_caveat'),
      ])
    : ''
  // A shared row already has a Disconnect tip, so the caveat joins it. A row
  // that is not shared has no tip to join, and the card rule allows one tip per
  // row and no new heading key, so there the caveat is a fact about the
  // current state and rides the status list instead (chatUseNote below).
  const kasSignInNote = signInInChat ? t('pages.connectionsPage.chat_use_kas_sign_in', { word: provider.slug }) : ''
  const connectedTipText = sharedGrant ? joinSentences([sharedText, backendCaveat, kasSignInNote]) : ''
  const chatUseNote = (backendLacksOauth || signInInChat) && !sharedGrant
  // The address the sign-in returns to, for an org admin's redirect allowlist:
  // one exact URI when Crew registers it, else the loopback origins on any port.
  const redirectValues = signInRedirect?.exact ? [signInRedirect.exact] : (signInRedirect?.anyPort ?? [])
  const redirect = redirectValues.length
    ? {
        caption: signInRedirect?.exact
          ? t('pages.connectionsPage.sign_in_redirect_exact')
          : t('pages.connectionsPage.sign_in_redirect_any_port'),
        values: redirectValues,
      }
    : undefined
  // The provider's org-admin checklist, when the registry names one, is a link
  // in the same tip as the caveat that sends the user there.
  const adminGuide = docSectionHref(provider.org_admin_guide)
  const link = adminGuide ? { href: adminGuide, label: t('pages.connectionsPage.org_admin_checklist_link') } : undefined
  // Only on a card that still needs its OAuth app; the page passes none once
  // the app's client is saved.
  const createApp = state === 'needs-configuration' && appManifest
    ? { provider: provider.name, manifest: appManifest }
    : undefined
  const prerequisiteTip = prerequisiteText || redirect ? (
    <PrerequisiteTip
      label={t('pages.connectionsPage.prerequisites_for_provider', { provider: provider.name })}
      heading={t('pages.connectionsPage.before_you_connect')}
      text={prerequisiteText}
      redirect={redirect}
      link={link}
    />
  ) : null
  const notOwnedHelp = (
    <span className="text-[12px] text-muted" data-testid="crew-sign-in-not-owned">
      <Trans
        i18nKey="pages.connectionsPage.crew_sign_in_not_owned_help"
        values={{ provider: provider.name }}
        components={{ mcpLink: <Link to={MCP_SERVERS_HREF} className="underline hover:text-accent" /> }}
      />
    </span>
  )
  const crewSignInSetup = (
    <>
      <PrerequisiteTip
        label={t('pages.connectionsPage.prerequisites_for_provider', { provider: provider.name })}
        heading={t('pages.connectionsPage.before_you_connect')}
        text={(
          // With an app to create, creating it is step 1 of the same numbered
          // list, and its last step says where the Client ID and Secret go.
          createApp ? (
            <Trans
              i18nKey="pages.connectionsPage.needs_crew_sign_in_with_app_help"
              values={{ provider: provider.name, tab: t('settings.tabs.agent.label') }}
              components={{ settingsLink: <Link to={settingsPath({ tab: 'agent' })} className="underline hover:text-accent" /> }}
            />
          ) : (
            <Trans
              i18nKey="pages.connectionsPage.needs_crew_sign_in_help"
              values={{ provider: provider.name, tab: t('settings.tabs.agent.label') }}
              components={{ settingsLink: <Link to={settingsPath({ tab: 'agent' })} className="underline hover:text-accent" /> }}
            />
          )
        )}
        app={createApp && { ...createApp, inSteps: true }}
      />
      <Link
        to={settingsPath({ tab: 'developer', sub: 'feature-previews', highlight: CREW_SIGN_IN_SETTING_ID })}
        className="inline-flex items-center gap-1.5 rounded-md bg-accent px-2.5 py-1.5 text-[12px] font-medium text-accent-fg hover:opacity-90"
      >
        <Settings2 className="w-3.5 h-3.5" aria-hidden="true" />
        {t('pages.connectionsPage.open_crew_sign_in_setting')}
      </Link>
    </>
  )
  // What stands in for Connect and Reconnect while the mint refuses this card: a
  // press would change the entry and then get 409 `crew_sign_in_required`.
  const mintRefusedHelp = crewMintRefused === 'not_owned' ? notOwnedHelp
    : crewMintRefused === 'sign_in_off' ? crewSignInSetup : null
  const runRelay = async () => {
    // Normalize a scheme-less mobile paste (#7406) and submit the normalized
    // form, mirroring the chat banner's relay affordance.
    const normalized = normalizeLoopbackReturnAddress(returnAddress)
    if (!isValidLoopbackReturnAddress(normalized)) {
      setInvalidReturnAddress(true)
      return
    }
    setInvalidReturnAddress(false)
    const delivered = await onRelay(normalized)
    if (delivered) setReturnAddress('')
  }

  // A card that needs the user stays open: a consent in flight (Re-open,
  // Cancel), a broken or unproven connection (its error and Reconnect). The
  // Google entry opens for the same states.
  const forcedOpen = state === 'waiting-for-approval' || state === 'needs-attention'
    || (state === 'not-verified' && !grantPending)
  const open = expand === undefined || expand.expanded || forcedOpen
  // The name toggles only when toggling changes what the card shows. A forced
  // open card cannot close, and a card with no OAuth app part already shows
  // its whole action row closed while it is not connected or needs setup, so
  // a chevron there would point at nothing.
  // An entry Crew's sign-in does not own never uses the OAuth app, so its card has no app part.
  const oauthPart = crewSignInNotOwned ? undefined : oauthPanel
  const showsMoreOpen = oauthPart !== undefined || (state !== 'not-connected' && state !== 'needs-configuration')
  const toggle = expand !== undefined && !forcedOpen && showsMoreOpen ? expand : undefined
  const reduceMotion = useReducedMotion()
  return (
    <motion.article
      layout={reduceMotion ? false : true}
      transition={CARD_LAYOUT_TRANSITION}
      id={`connection-${provider.slug}`}
      hidden={hidden}
      data-state={state}
      className={`relative flex flex-col rounded-lg border bg-card p-3.5 shadow-sm transition-colors ${open && oauthPart !== undefined ? 'xl:col-span-2 2xl:col-span-3 ' : ''}${
        highlighted ? 'border-accent ring-1 ring-accent/40' : state === 'needs-attention' ? 'border-danger/40' : 'border-border'
      }`}
    >
      <header className="flex items-center gap-2.5">
        <span className="flex shrink-0 items-center" title={provenance} aria-label={provenance} role="img">
          {logo ?? (
            <span
              className={`flex h-5 w-5 items-center justify-center rounded text-[11px] font-bold ${PROVIDER_TONES[provider.slug] || 'bg-accent text-accent-fg'}`}
              aria-hidden="true"
              // A brand's initial, not prose: kept out of the render-time i18n scan.
              data-i18n-opaque=""
            >
              {provider.name.slice(0, 1)}
            </span>
          )}
        </span>
        <h3 className="-m-1 min-w-0 flex-1 truncate p-1 text-[14px] font-semibold text-text-strong">
          {toggle ? (
            <button
              type="button"
              onClick={toggle.onToggle}
              aria-expanded={open}
              aria-controls={toggle.panelId}
              className="inline-flex max-w-full items-center gap-1 border-none bg-transparent p-0 text-left font-semibold text-text-strong hover:text-accent focus-visible:rounded-md"
            >
              <span className="min-w-0 truncate">{provider.name}</span>
              <ChevronDown className={`h-3.5 w-3.5 shrink-0 transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden="true" />
            </button>
          ) : provider.name}
        </h3>
        <ConnectionStateBadge state={state} managedInMcpServers={crewSignInNotOwned} />
      </header>

      {/* A two-line FLOOR with a three-line ceiling, not a fixed height. The
          value props differ in length -- GitLab's wraps to two lines where
          Notion's takes one -- and text that sizes to its own copy makes each card
          as tall as its description, so a row renders ragged. Reserving two lines
          fixes that for every English value prop (the longest, GitLab's, is 83
          chars and takes exactly two).

          The ceiling is three rather than two because pinning it at two would
          CLIP, and the clipped tail is the consequential part: GitLab's copy ends
          in "this grant can also write", and translations run materially longer
          (Italian 97 chars, Russian Notion 78 vs 58) -- so at the 3-column width a
          verbose locale could hide a write-scope disclosure behind a hover-only
          `title` that touch and keyboard users cannot reach. Growing that one card
          by a line is the cheaper failure. Same trio as the agents gallery card,
          which pins an exact height because no permission scope rides in its
          text. */}
      <p
        className="mb-2.5 mt-1.5 line-clamp-3 min-h-[34px] min-w-0 text-[12.5px] leading-[17px] text-muted"
        title={valueProp}
      >
        {valueProp}
      </p>

      {/* Closed, a card shows its name, status and value prop, plus the one
          next step a new user needs: Connect on a not-connected card, Configure
          (which is the expand) on a missing client. Every other action and the
          OAuth app form open with the card. */}
      {(open || state === 'needs-configuration' || state === 'not-connected') && <div id={expand?.panelId} className="mt-auto">
        {state === 'not-connected' && tenantSuffix && !mintRefusedHelp && (
          // A form the state needs (the address Connect signs in at), not a caveat
          // on the action: it stays inline like the return-address relay. The line
          // under the field is the field's own description, its computed result
          // or its validation error, never free card prose.
          <div className="mb-2.5">
            <label htmlFor={`tenant-${provider.slug}`} className="block text-[11px] font-medium text-text">
              {t('pages.connectionsPage.tenant_address_label', { provider: provider.name })}
            </label>
            <Input
              id={`tenant-${provider.slug}`}
              type="text"
              inputMode="url"
              value={tenantInput}
              onChange={event => {
                tenantEditedRef.current = true
                setTenantInput(event.target.value)
              }}
              {...ime.bindEnter({ onEnter: () => { if (tenantUrl && !busy) void startMint(() => onConnect(tenantInput)) } })}
              // A brand host, not prose: kept out of the render-time i18n scan.
              placeholder={`abc12345.${tenantSuffix}`}
              autoComplete="off"
              spellCheck={false}
              aria-invalid={tenantInvalid}
              aria-describedby={tenantInvalid || tenantUrl ? `tenant-${provider.slug}-hint` : undefined}
              className="mt-1 w-full min-w-0 font-mono text-[11px]"
            />
            {tenantInvalid ? (
              <span id={`tenant-${provider.slug}-hint`} role="alert" className="mt-1 block text-[11px] text-danger">
                {t('pages.connectionsPage.tenant_address_invalid', { provider: provider.name, example: `abc12345.${tenantSuffix}` })}
              </span>
            ) : tenantUrl ? (
              <output id={`tenant-${provider.slug}-hint`} htmlFor={`tenant-${provider.slug}`} aria-live="polite" className="mt-1 block break-all text-[11px] text-muted">
                {t('pages.connectionsPage.tenant_address_preview', { url: tenantUrl })}
              </output>
            ) : null}
          </div>
        )}
        {state === 'not-connected' && (
          <div className="flex items-center justify-between gap-3">
            <a href={provider.docs_url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-[12px] text-muted hover:text-text">
              {t('pages.connectionsPage.documentation')} <ExternalLink className="w-3 h-3" aria-hidden="true" />
            </a>
            <div className="flex items-center gap-2">
              {mintRefusedHelp ?? <>
                {prerequisiteTip}
                <Btn primary onClick={() => void startMint(() => onConnect(tenantSuffix ? tenantInput : undefined))} disabled={!!busy || (!!tenantSuffix && !tenantUrl)}>
                  {busy === 'connect' && <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />}
                  {busy === 'connect' ? t('pages.connectionsPage.connecting') : t('pages.connectionsPage.connect')}
                </Btn>
              </>}
            </div>
          </div>
        )}

        {state === 'waiting-for-approval' && (
          <div className="space-y-3">
            <div className="text-[13px] font-medium text-text-strong">
              {/* Connect opens the approval tab itself, so "finish approving in
                  your browser" can name a window that exists -- but only when the
                  browser granted one. `oauth.minted` cannot carry this: it stays
                  false for the whole poll window, so gating on it told a
                  blocked-popup user to finish in a browser page they never got.
                  The click's own outcome decides instead, and a flow this card did
                  not start (`none`) keeps the original rule.

                  The desktop shell has no tab of its own to name: it hands the URL
                  to the OS default browser when it arrives (`external`), and until
                  then nothing is open anywhere, so the neutral heading is the only
                  true one -- the browser-tab claim would be about a window the app
                  never opens. */}
              {isElectron
                ? t(clickTab === 'external'
                  ? 'pages.connectionsPage.approval_opened_in_default_browser'
                  : 'pages.connectionsPage.waiting_for_approval')
                : t(clickTab === 'open' || (clickTab === 'none' && !oauth?.minted)
                  ? 'pages.connectionsPage.finish_approving_in_browser'
                  : 'pages.connectionsPage.waiting_for_approval')}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {approvalUrl ? (
                <a href={approvalUrl} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-[12px] font-medium text-accent hover:text-accent-hover">
                  {t('pages.connectionsPage.reopen_approval')} <ExternalLink className="w-3 h-3" aria-hidden="true" />
                </a>
              ) : (
                <span className="inline-flex items-center gap-1 text-[12px] text-muted" aria-live="polite">
                  <Loader2 className="w-3 h-3 animate-spin motion-reduce:animate-none" aria-hidden="true" />
                  {t('pages.connectionsPage.waiting_for_approval_address')}
                </span>
              )}
              {/* The focus heir when Connect/Reconnect unmounted into this state:
                  the mint made Cancel the only action here, so the keyboard user
                  the unmount stranded lands on it. Cancel itself is optimistic
                  (it drops the wait synchronously rather than running a tracked
                  action), so it needs no busy-focus guard of its own; it is only
                  ever disabled while a SEPARATE action (the relay) holds `busy`. */}
              <Btn ref={waitingPrimaryRef} className="ml-auto" onClick={() => void onCancel()} disabled={!!busy}>
                <X className="w-3.5 h-3.5" aria-hidden="true" /> {t('pages.connectionsPage.cancel')}
              </Btn>
            </div>
            <div className="rounded-md border border-warn/30 bg-warn-subtle p-2.5">
              <p className="m-0 text-[11px] leading-relaxed text-text">
                {t('pages.connectionsPage.remote_gateway_help')}
              </p>
              <div className="mt-2 block text-[11px] font-medium text-text">
                {t('pages.connectionsPage.return_address')}
              </div>
              <div className="mt-1 flex gap-1.5">
                <input
                  id={`return-address-${provider.slug}`}
                  type="url"
                  aria-label={t('pages.connectionsPage.return_address')}
                  value={returnAddress}
                  onChange={event => {
                    setReturnAddress(event.target.value)
                    if (invalidReturnAddress) setInvalidReturnAddress(false)
                  }}
                  {...ime.bindEnter({ onEnter: () => { if (busy !== 'relay') void runRelay() } })}
                  placeholder={t('pages.connectionsPage.return_address_placeholder')}
                  autoComplete="off"
                  spellCheck={false}
                  // `readOnly`, not `disabled`, while the relay runs: the card
                  // stays in waiting-for-approval throughout, so a `disabled`
                  // input would drop the focus of the keyboard user who just
                  // submitted it. readOnly keeps it in the tab order and
                  // uneditable; the Enter guard above and the button guard below
                  // refuse a re-submit.
                  readOnly={busy === 'relay'}
                  aria-invalid={invalidReturnAddress}
                  aria-describedby={invalidReturnAddress ? `return-address-error-${provider.slug}` : undefined}
                  className="min-w-0 flex-1 rounded-md border border-border bg-bg px-2.5 py-1.5 font-mono text-[11px] text-text read-only:opacity-60 read-only:cursor-not-allowed focus-ring-accent"
                />
                {/* The relay keeps the card in waiting-for-approval, so this button
                    stays mounted while it runs: aria-disabled (not disabled) holds
                    its focus, and the guard refuses a second submit. It is still
                    hard-disabled before an address is typed, which is a precondition
                    not an in-flight state, so that keeps the native attribute. */}
                <Btn
                  primary
                  onClick={() => { if (busy !== 'relay') void runRelay() }}
                  disabled={!returnAddress.trim() && busy !== 'relay'}
                  aria-disabled={busy === 'relay' || undefined}
                  aria-busy={busy === 'relay' || undefined}
                  // Mirror the primary Btn's native `disabled:` look (ui.tsx) so
                  // the busy appearance is unchanged: a native-disabled primary
                  // turns grey (bg-bg-hover/text-muted/no border/no shadow), not
                  // just faded, so aria-disabled must repaint the same way rather
                  // than leave an accent button that still looks pressable.
                  className="aria-disabled:bg-bg-hover aria-disabled:text-muted aria-disabled:border-transparent aria-disabled:shadow-none aria-disabled:opacity-60 aria-disabled:cursor-not-allowed aria-disabled:hover:bg-bg-hover aria-disabled:hover:shadow-none aria-disabled:active:scale-100"
                >
                  {busy === 'relay' && <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />}
                  {busy === 'relay' ? t('pages.connectionsPage.relaying') : t('pages.connectionsPage.complete_connection')}
                </Btn>
              </div>
              {invalidReturnAddress && (
                <p id={`return-address-error-${provider.slug}`} role="alert" className="mb-0 mt-1.5 text-[11px] text-danger">
                  {t('pages.connectionsPage.invalid_return_address')}
                </p>
              )}
            </div>
          </div>
        )}

        {state === 'needs-configuration' && (
          <div className="flex items-center justify-between gap-3">
            <a href={provider.docs_url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-[12px] text-muted hover:text-text">
              {t('pages.connectionsPage.documentation')} <ExternalLink className="w-3 h-3" aria-hidden="true" />
            </a>
            <div className="flex items-center gap-2">
              {/* The one-time-setup explanation is a caveat about the action
                  beside it, so it rides in the same warning tip every other
                  card state uses for its pre-action caveat -- never as a band
                  above the action row. The badge already says what state the
                  card is in; the tip says what pressing the button entails. */}
              {/* Not on a Google product row: its OAuth app is the shared part
                  below the rows, and this tip names a Configure button the row
                  does not have. */}
              {/* An entry Crew's sign-in does not own gets none of the blocks
                  below: the mint refuses it, and its sign-in is already on. One
                  line says why there is no Connect and links to the entry. */}
              {crewSignInNotOwned && notOwnedHelp}
              {/* No Connect and no OAuth app step yet: this provider's client
                  never leaves the vault, so the card can connect only once Crew
                  does the sign-in. The link opens the switch that turns that on. */}
              {needsCrewSignIn && !crewSignInNotOwned && crewSignInSetup}
              {!needsCrewSignIn && !crewSignInNotOwned && expand && !open && (
                <PrerequisiteTip
                  label={t('pages.connectionsPage.prerequisites_for_provider', { provider: provider.name })}
                  heading={t('pages.connectionsPage.before_you_connect')}
                  // With an app to create, its line already says what Set up {provider}
                  // does; the generic setup text would describe a second way.
                  text={createApp ? '' : t('pages.connectionsPage.needs_configuration_help', { provider: provider.name })}
                  app={createApp}
                />
              )}
              {/* Not a Connect button: the missing step is the OAuth app part,
                  which opens in place on this card. Only the owner can save it. */}
              {/* Shown only while closed: once open, the form below is the
                  next step and the name toggle closes the card. */}
              {!needsCrewSignIn && !crewSignInNotOwned && expand && !open && oauthPanel !== undefined && (
                <Btn
                  primary
                  onClick={expand.onToggle}
                  aria-expanded={expand.expanded}
                  aria-controls={expand.panelId}
                >
                  <Settings2 className="w-3.5 h-3.5" aria-hidden="true" />
                  {t('pages.connectionsPage.set_up_provider', { provider: provider.name })}
                </Btn>
              )}
            </div>
          </div>
        )}

        {state === 'not-verified' && (
          <div className="space-y-3">
            <div className="flex items-start gap-2 rounded-md border border-warn/30 bg-warn-subtle p-2.5 text-[12px] text-text">
              <KeyRound className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warn" aria-hidden="true" />
              {/* Three substates share this card. `grantPresent === false` is a
                  CONFIRMED verdict (the status feed stat'd kiro-cli's grant
                  artifacts and found none), and `grantUnproven` is a Connect on
                  this page whose check just failed, so both name the held fact
                  instead of hedging "cannot see the authorization" — the hedge
                  is only honest while the verdict is indeterminate. */}
              <span>
                {grantPresent === false
                  ? t('pages.connectionsPage.not_authorized_help', { provider: provider.name })
                  : grantUnproven
                    ? t('pages.connectionsPage.grant_unproven_help', { provider: provider.name })
                    : t('pages.connectionsPage.not_verified_help', { provider: provider.name })}
              </span>
            </div>
            <div className="flex items-center justify-end gap-2">
              {mintRefusedHelp ?? <>
                {prerequisiteTip}
                <Btn primary onClick={() => void startMint(onReconnect)} disabled={!!busy}>
                  {busy === 'connect' ? <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" /> : <KeyRound className="w-3.5 h-3.5" aria-hidden="true" />}
                  {busy === 'connect' ? t('pages.connectionsPage.connecting') : t('pages.connectionsPage.connect')}
                </Btn>
              </>}
            </div>
          </div>
        )}

        {state === 'connected' && (
          <div className="space-y-3">
            {(connectedSince || server?.connectedSince || chatUseNote) && (
              <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-[12px]">
                {(connectedSince || server?.connectedSince) && (
                  <>
                    <dt className="text-muted">{t('pages.connectionsPage.connected_since')}</dt>
                    <dd className="m-0 text-text">{fmtDate((connectedSince || server?.connectedSince) as string)}</dd>
                  </>
                )}
                {chatUseNote && (
                  <>
                    <dt className="text-muted">{t('pages.connectionsPage.chat_use_label')}</dt>
                    <dd className="m-0 text-text">{backendLacksOauth ? t('pages.connectionsPage.chat_use_lacks_oauth') : kasSignInNote}</dd>
                  </>
                )}
              </dl>
            )}
            {/* The shared-grant state (shared with whom, or could-not-confirm)
                and its disconnect/reconnect caveat BOTH ride in the single
                action-row PrerequisiteTip below, never an always-visible band:
                the connection-card-caveat-tip rule keeps one triangle per action
                and the card the same height in every state. */}
            {/* Test and Disconnect are visually separated groups (never three
                peer buttons): the shared-grant caveat tip sits in the Disconnect
                group, immediately before Disconnect, because it qualifies that
                action -- the connection-card-caveat-tip convention. Its heading
                and label name the Disconnect it qualifies, never the
                pre-connect "Before you connect" (#26890): the card is already
                connected. */}
            <div className={`flex items-center gap-2 ${crewHeld ? 'justify-end' : 'justify-between'}`}>
              {/* Test runs on Kiro CLI's grant; a Crew-held sign-in has none, and
                  the gateway refuses it (409 crew_oauth_test_unsupported, or
                  kas_sign_in_test_unsupported for a Connect on the KAS engine). */}
              {/* Its own test in flight marks it aria-disabled, not disabled:
                  a disabled button leaves the tab order and drops the focus of
                  the keyboard user who just pressed it. Another action or a
                  sibling's test still disables it outright. */}
              {!crewHeld && <Btn
                onClick={() => { if (busy !== 'test') void onTest() }}
                disabled={(!!busy && busy !== 'test') || !!testingProvider}
                aria-disabled={busy === 'test' || undefined}
                className="aria-disabled:opacity-60 aria-disabled:cursor-default aria-disabled:hover:bg-transparent aria-disabled:hover:border-border aria-disabled:active:scale-100"
                title={testingProvider ? t('pages.connectionsPage.test_blocked_by_sibling', { provider: testingProvider }) : undefined}
                aria-label={testingProvider ? t('pages.connectionsPage.test_blocked_by_sibling', { provider: testingProvider }) : undefined}
              >
                {busy === 'test' ? <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" /> : <RotateCw className="w-3.5 h-3.5" aria-hidden="true" />}
                {busy === 'test' ? t('pages.connectionsPage.testing') : t('pages.connectionsPage.test_connection')}
              </Btn>}
              <div className="flex items-center gap-2">
                {/* ONE tip for the row (connection-card-caveat-tip): the
                    shared-grant fact and the backend caveat merge into a
                    single bubble beside Disconnect. The shared label names the
                    shared sign-in only when there is one. */}
                {connectedTipText ? (
                  <PrerequisiteTip
                    label={
                      sharedGrant
                        ? t('pages.connectionsPage.shared_signin_for_provider', { provider: provider.name })
                        : t('pages.connectionsPage.prerequisites_for_provider', { provider: provider.name })
                    }
                    heading={t('pages.connectionsPage.before_you_disconnect')}
                    text={connectedTipText}
                  />
                ) : null}
                {/* A FAILED disconnect leaves the card connected with Disconnect
                    still mounted, so aria-disabled (not disabled) holds the focus
                    of the keyboard user who pressed it; the guard refuses a second
                    press. A different action (Test) still disables it outright. */}
                <Btn
                  danger
                  onClick={() => { if (busy !== 'disconnect') void onDisconnect() }}
                  disabled={!!busy && busy !== 'disconnect'}
                  aria-disabled={busy === 'disconnect' || undefined}
                  aria-busy={busy === 'disconnect' || undefined}
                  className="aria-disabled:opacity-30 aria-disabled:cursor-not-allowed aria-disabled:hover:bg-transparent aria-disabled:hover:border-border aria-disabled:active:scale-100"
                >
                  <Unplug className="w-3.5 h-3.5" aria-hidden="true" /> {t('pages.connectionsPage.disconnect')}
                </Btn>
              </div>
            </div>
          </div>
        )}

        {state === 'needs-attention' && (
          <div className="space-y-3">
            {/* The headline is copy selected by evidence (verdict vs could-not-reach);
                the raw detail stays the ErrorNotice `message` so the journal lookup
                key keeps its structured context. Detail absent: the headline itself
                is the message so the notice still renders. askAgent is OFF while
                any OAuth app form on the page holds unsaved input: the hand-off
                opens chat and would drop it. Otherwise nothing unsaved is lost. */}
            <ErrorNotice
              title={(oauth?.error || server?.error) ? t(
                errorIndicatesProviderRejection(oauth?.error || server?.error)
                  ? 'pages.connectionsPage.connection_invalid'
                  : 'pages.connectionsPage.connection_unreachable',
                { provider: provider.name },
              ) : undefined}
              message={oauth?.error || server?.error || t(
                'pages.connectionsPage.connection_unreachable',
                { provider: provider.name },
              )}
              askAgent={handOffAllowed}
            />
            <div className="flex items-center justify-end gap-2">
              {/* Reconnect runs the mint, which moves the card to
                  waiting-for-approval and unmounts this button; the handoff
                  there lands focus on Cancel. It has no in-flight state of its
                  own to stay mounted for -- hence native `disabled`. */}
              {mintRefusedHelp ?? <>
                {prerequisiteTip}
                <Btn primary onClick={() => void startMint(onReconnect)} disabled={!!busy}>
                  {busy === 'connect' ? <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" /> : <RotateCw className="w-3.5 h-3.5" aria-hidden="true" />}
                  {busy === 'connect' ? t('pages.connectionsPage.reconnecting') : t('pages.connectionsPage.reconnect')}
                </Btn>
              </>}
            </div>
          </div>
        )}
      </div>}

      {/* Hidden, not unmounted, while closed: closing the card keeps a typed
          but unsaved Client ID and secret. */}
      {oauthPart !== undefined && (
        <div className="mt-3 border-t border-border pt-3" hidden={!open}>
          {oauthPart}
        </div>
      )}

      {feedbackSlots.length > 0 && (
        <div data-slot="connection-feedback" className="mt-3 grid text-[11px]">
          {feedbackSlots.map(slot => {
            const visible = slot.slug === provider.slug
            if (!visible) {
              const revokeLabel = slot.value.revoke
                ? t('pages.connectionsPage.revoke_at_provider', { provider: slot.value.revoke.provider })
                : ''
              const helpLabel = slot.value.help
                ? t('pages.connectionsPage.documentation')
                : ''
              const settingLabel = slot.value.crewSignIn
                ? t('pages.connectionsPage.open_crew_sign_in_setting')
                : ''
              return (
                <div
                  key={slot.slug}
                  aria-hidden="true"
                  data-placeholder={[slot.value.crewSignIn?.text ?? slot.value.text, slot.value.detail, revokeLabel, helpLabel, settingLabel].filter(Boolean).join(' ')}
                  className="invisible col-start-1 row-start-1 before:content-[attr(data-placeholder)]"
                />
              )
            }
            const isError = slot.value.kind === 'error'
            // A card that MCP sign-in by Kiro Crew would serve once turned on: the
            // line that names that switch, with its link.
            const crewSignInText = crewSignInOffered ? slot.value.crewSignIn?.text : undefined
            const shownText = crewSignInText ?? slot.value.text
            return (
              <div
                key={slot.slug}
                // An `error` renders through `ErrorNotice`, which supplies its OWN
                // role="alert" -- a second one here would announce twice and make
                // a by-role lookup ambiguous. Non-error kinds keep this wrapper's
                // role, because they have no shared surface of their own.
                role={isError ? undefined : (slot.value.kind === 'success' ? 'status' : 'alert')}
                className={`col-start-1 row-start-1 ${
                  slot.value.kind === 'error'
                    ? 'text-danger'
                    : slot.value.kind === 'warning'
                      ? 'text-warn'
                      : 'text-ok'
                }`}
              >
                {isError ? (
                  /* No hand-off: the waiting card renders the return-address
                     paste-back input, whose typed value lives only in card-local
                     state and is cleared ONLY on a delivered relay or a spent
                     approval (an address no retry can deliver) -- so after a
                     FAILED relay the address the user must retry with is still
                     sitting in that input, and the hand-off navigates to the chat
                     and unmounts this gallery, discarding it. That covers the
                     generic action failure; the single-flight refusal separately
                     has no diagnosis to hand over, being self-describing and
                     self-correcting (wait for the running test, click again). */
                  <ErrorNotice variant="inline" message={shownText} report={slot.value.report} />
                ) : shownText}
                {slot.value.detail && (
                  <>
                    {' '}
                    <span className="mt-1 block">{slot.value.detail}</span>
                  </>
                )}
                {slot.value.revoke && (
                  <>
                    {' '}
                    <a href={slot.value.revoke.href} target="_blank" rel="noopener noreferrer" className="font-medium text-accent hover:text-accent-hover">
                      {t('pages.connectionsPage.revoke_at_provider', { provider: slot.value.revoke.provider })} <ExternalLink className="lucide-inline" aria-hidden="true" />
                    </a>
                  </>
                )}
                {slot.value.help && (
                  <>
                    {' '}
                    <a href={slot.value.help.href} target="_blank" rel="noopener noreferrer" className="font-medium text-accent hover:text-accent-hover">
                      {t('pages.connectionsPage.documentation')} <ExternalLink className="lucide-inline" aria-hidden="true" />
                    </a>
                  </>
                )}
                {crewSignInText && (
                  <>
                    {' '}
                    <Link
                      to={settingsPath({ tab: 'developer', sub: 'feature-previews', highlight: CREW_SIGN_IN_SETTING_ID })}
                      className="font-medium text-accent hover:text-accent-hover"
                    >
                      {t('pages.connectionsPage.open_crew_sign_in_setting')}
                    </Link>
                  </>
                )}
              </div>
            )
          })}
        </div>
      )}
    </motion.article>
  )
}

// `ConnectionsPage.tsx` renders one per provider.
export { ConnectionCard, ConnectionStateBadge, PrerequisiteTip }
