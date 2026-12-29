import { useEffect, useRef, useState } from 'react'
import { KeyRound, ExternalLink, Loader2 } from 'lucide-react'

import { ownerGateRefusal } from '../../api/apiError'
import { CALLER_CHANGED_EVENT, MINT_STATE_CALLER_CHANGED_EVENT } from '../../api/callerChannel'
import { acpBackendName } from '../../api/acpBackend'
import { api, type ConnectionMintState } from '../../api/client'
import { i18nT } from '../../i18n/t'
import type { McpHarnessSignInUnused, McpKasChatSignIn } from '../../types'
import ErrorNotice from '../../components/ErrorNotice'
import ShownLink from '../../components/ShownLink'
import { CrewSignInSettingLink } from '../../components/CrewSignInSettingLink'
import OAuthRelayAffordance, { isSafeOAuthUrl, probeShowsSignedIn, type RelayStrings } from '../../components/OAuthRelayAffordance'
import { OAUTH_ENDPOINT_ALLOWLIST_GUIDE_URL } from '../../utils/docsLink'
import { useMcpHandoffHint, useMcpHandoffWouldLoseEdits } from '../connections/mcpStagedEditsContext'
import { mintFailureText } from '../connections/mintFailureText'

/** How long a mint may sit in minting/waiting without producing an approval URL
 *  before the flow gives up and offers a retry. 30 polls at 2s. */
const POLL_INTERVAL_MS = 2_000
const MAX_POLLS = 30

/** After the approval URL arrives we keep polling the SAME mint feed for the
 *  local authorize to complete: a `localhost`-callback sign-in never round-trips
 *  through this component (no relay is pasted), so without this poll the row
 *  sticks on "Authorize {{name}}". 150 polls at 2s ≈ 5 min, then stop silently —
 *  the row's badge is the source of truth and the user can re-probe. A caller
 *  change still drops the link after the cap: the phase stays `authorize`, so the
 *  caller-change listener below stays armed. Mirrors
 *  ConnectionsPage's post-authorize mint reconciliation. */
const MAX_AUTHORIZE_POLLS = 150

type Phase = 'idle' | 'minting' | 'authorize' | 'error'

/** The relay strings this table reuses from the chat banner's catalog, so the
 *  shared affordance carries one set of copy across both surfaces. */
function relayStrings(): RelayStrings {
  return {
    disclosure: i18nT('pages.chat.mcpOAuthBanner.relay_disclosure'),
    remoteGatewayHint: i18nT('pages.chat.mcpOAuthBanner.remote_gateway_hint'),
    completeConnection: i18nT('pages.chat.mcpOAuthBanner.complete_connection'),
    relaying: i18nT('pages.chat.mcpOAuthBanner.relaying'),
    codeDelivered: i18nT('pages.chat.mcpOAuthBanner.code_delivered'),
    deliveryTimeout: i18nT('pages.chat.mcpOAuthBanner.delivery_timeout'),
    relayFailed: i18nT('pages.chat.mcpOAuthBanner.relay_failed'),
    relaySuperseded: i18nT('pages.chat.mcpOAuthBanner.relay_superseded'),
  }
}

/**
 * In-place sign-in for an OAuth MCP server, shown in the MCP Servers table when
 * a remote row needs a sign-in or its held grant may have stopped working. It
 * reuses the SAME headless mint machinery the Connections cards use (a mint
 * starts a one-server approval flow, the mint state feeds the approval URL) plus
 * the shared paste-back relay for remote gateways.
 *
 * It never mints for a caller-supplied URL: a provider target is bounded by the
 * registry, and a server target names an entry in the owner's own config, whose
 * URL the gateway reads itself. It also never
 * claims the server is signed in: the row's status badge stays the single source
 * of truth, so on a successful relay this only invalidates ['mcp-servers'] so the
 * next probe repaints the row.
 *
 * Unlike the chat banner, this surface has NO out-of-band completion signal — its
 * only feedback is the row badge — so the relay's terminal dead-ends (a 409
 * `approval_superseded` and the 60s delivery timeout) are routed to THIS
 * component's `error` phase (a real "Try again" control), via `onDeadEnd`,
 * instead of the banner's inline "click X" copy that has no such control here.
 */
/** What the row signs in to: a curated Connections provider by its registry
 *  slug, or a remote server the owner configured, by its exact name. Both run on
 *  the same mint engine; only the request that names the target differs. */
export type McpSignInTarget = { slug: string } | { server: string }

function mintFor(target: McpSignInTarget) {
  return 'slug' in target ? api.connectionsMint(target.slug) : api.connectionsMintServer(target.server)
}

function mintStateFor(target: McpSignInTarget) {
  return 'slug' in target ? api.connectionsMintState(target.slug) : api.connectionsMintServerState(target.server)
}

type McpRowSignInProps = {
  target: McpSignInTarget
  serverName: string
  /** The row already holds a grant: the control reads "Sign in again". The mint
   *  checks the held grant first and asks for consent only when it does not work. */
  again?: boolean
  /** The row's `kasChatSignIn`: chats run on KAS and do not use the sign-in this
   *  row holds or offers (#24693), so the row says where theirs comes from. */
  kasChatNote?: McpKasChatSignIn
  /** The row's `harnessSignInUnused`: chats run on a harness that does not use
   *  the sign-in this row holds or offers, so the row says so. */
  harnessNote?: McpHarnessSignInUnused
  /** Start the sign-in as soon as the control appears: the press that opened it was
   *  already the request. */
  autoStart?: boolean
  /** Called once `autoStart` was acted on, so a later mount does not start again. */
  onStarted?: () => void
  /** Told while a sign-in is under way or has failed here, so the page keeps this
   *  control mounted when it shows something else. */
  onLive?: (serverName: string, live: boolean) => void
}

/**
 * The row's sign-in control, plus one line when a KAS chat does not use its
 * sign-in. `chat`: the sign-in is not saved where a KAS chat reads it (it lands in
 * kiro-cli's cache, or stays in the memory of the engine that made it), so the
 * chat asks with its own Authorize card. `again`: a sign-in made here
 * is saved for KAS chats, but the one the row holds is kiro-cli's only. The control
 * itself is unchanged; the line only says where the sign-in a KAS chat uses happens.
 * A sign-in the engine did not save returns the control to Sign in with a line
 * that says so.
 */
export default function McpRowSignIn({ kasChatNote, harnessNote, ...props }: McpRowSignInProps) {
  // One wrapper, with the control always its first child, so a list refetch
  // that flips the line never remounts the control mid-sign-in. `max-w-full` here and
  // on the authorize form: `items-start` would size both to the one-line approval
  // address, which has to scroll inside the row instead.
  return (
    <span className="flex max-w-full flex-col items-start gap-1">
      <McpRowSignInControl {...props} />
      {kasChatNote && (
        <span className="text-warn text-[12px]" data-testid="mcp-sign-in-kas-chat-note">
          {kasChatNote === 'again'
            ? i18nT('pages.overview.mcpTab.sign_in_kas_chat_again_note')
            : i18nT('pages.overview.mcpTab.sign_in_kas_chat_note')}
        </span>
      )}
      {harnessNote && <HarnessSignInNote note={harnessNote} />}
    </span>
  )
}

/**
 * The line for a chat harness that does not use this row's sign-in: the row's
 * Sign in runs on Kiro CLI and the grant it reads is Kiro CLI's or Kiro Agent's.
 * It never says the chat has no tools: a sign-in made inside the harness itself
 * may still work. Where the harness reaches MCP sign-in by Kiro Crew, the line
 * also says turning it on gives those chats a sign-in that works, and links to it.
 */
export function HarnessSignInNote({ note }: { note: McpHarnessSignInUnused }) {
  const harness = acpBackendName({ id: note.backend })
  return (
    <span className="text-warn text-[12px]" data-testid="mcp-sign-in-harness-note">
      {note.crewSignIn
        ? i18nT('pages.overview.mcpTab.sign_in_harness_crew_note', { harness })
        : i18nT('pages.overview.mcpTab.sign_in_harness_note', { harness })}
      {note.crewSignIn && (
        <>
          {' '}
          <CrewSignInSettingLink />
        </>
      )}
    </span>
  )
}

function McpRowSignInControl({
  target,
  serverName,
  again = false,
  autoStart = false,
  onStarted,
  onLive,
}: Omit<McpRowSignInProps, 'kasChatNote' | 'harnessNote'>) {
  const [phase, setPhase] = useState<Phase>('idle')
  const [oauthUrl, setOauthUrl] = useState('')
  const [error, setError] = useState('')
  // The refused endpoint the error names, so the row can show where to list it.
  const [rejectedEndpoint, setRejectedEndpoint] = useState('')
  // The last sign-in was granted with "Remember MCP sign-ins across sessions" off.
  const [notSaved, setNotSaved] = useState(false)
  // Guards a stale poll loop from a superseded attempt writing state after the
  // component started a new mint or unmounted.
  const attemptRef = useRef(0)
  // The hand-off navigates to /chat, which would drop the table's staged edits.
  const handoffWouldLoseEdits = useMcpHandoffWouldLoseEdits()
  const handoffHint = useMcpHandoffHint()

  useEffect(() => () => { attemptRef.current += 1 }, [])
  const live = phase !== 'idle'
  useEffect(() => {
    if (!live) return
    onLive?.(serverName, true)
    return () => onLive?.(serverName, false)
  }, [live, onLive, serverName])

  /** A mint that ended `failed`/`expired`, in the sentence the Connections card
   *  says for the same reason. A URL the credential gate refused also names its
   *  endpoint when the backend could reduce it to one: retrying alone never clears
   *  that refusal, and the endpoint is what the user lists in oauth_endpoints.json. */
  const failMint = ({ state, reason, rejected_endpoint: endpoint = '', port }: ConnectionMintState) => {
    setPhase('error')
    setRejectedEndpoint(reason === 'mint_url_rejected' ? endpoint : '')
    setError(mintFailureText(serverName, { reason: reason ?? state, endpoint, port })
      ?? i18nT('pages.overview.mcpTab.sign_in_mint_failed'))
  }

  /** A mint that ended `granted`: a fresh probe repaints the row, then back to idle. */
  const endGranted = async (state: ConnectionMintState, attempt: number) => {
    await probeShowsSignedIn(serverName)
    if (attemptRef.current !== attempt) return
    setNotSaved(state.not_saved === true)
    setPhase('idle')
  }

  const stopRefusedPoll = (error: unknown, attempt: number) => {
    if (attemptRef.current !== attempt) return true
    const refusal = ownerGateRefusal(error)
    if (!refusal) return false
    setOauthUrl('')
    setPhase('error')
    setError(refusal === 'stale' ? i18nT('api.client.stale_owner_session') : i18nT('pages.overview.mcpTab.sign_in_link_owner_only'))
    return true
  }

  const startSignIn = async () => {
    const attempt = (attemptRef.current += 1)
    setPhase('minting')
    setError('')
    setRejectedEndpoint('')
    setOauthUrl('')
    setNotSaved(false)
    try {
      await mintFor(target)
    } catch {
      if (attemptRef.current !== attempt) return
      setPhase('error')
      setError(i18nT('pages.overview.mcpTab.sign_in_mint_failed'))
      return
    }
    await pollForUrl(attempt)
  }

  /** Poll the mint feed for the approval URL. The mint activates a one-server
   *  spec on the backend; the URL appears once kiro-cli has produced it. */
  const pollForUrl = async (attempt: number) => {
    for (let i = 0; i < MAX_POLLS; i += 1) {
      await new Promise(resolve => setTimeout(resolve, POLL_INTERVAL_MS))
      if (attemptRef.current !== attempt) return
      let state
      try {
        state = await mintStateFor(target)
      } catch (error) {
        if (stopRefusedPoll(error, attempt)) return
        continue
      }
      if (attemptRef.current !== attempt) return
      const url = state.oauth_url || ''
      if (url && isSafeOAuthUrl(url)) {
        setOauthUrl(url)
        setPhase('authorize')
        // Keep watching the same feed: a successful LOCAL authorize completes on
        // the gateway with no paste-back, so nothing else would move this off
        // the authorize view. attempt-guarded so a superseding mint cancels it.
        void pollAuthorize(attempt)
        return
      }
      if (state.state === 'granted') {
        // The sign-in completed without this attempt ever producing a URL — a
        // concurrent flow (another tab, a chat session) finished first. Probe
        // so the repainted row shows the grant; without it the loop would run
        // out and report a false timeout on an already-signed-in server.
        await endGranted(state, attempt)
        return
      }
      if (state.state === 'failed' || state.state === 'expired') {
        failMint(state)
        return
      }
    }
    setPhase('error')
    setError(i18nT('pages.overview.mcpTab.sign_in_timeout'))
  }

  /** After the approval URL is shown, keep polling the mint feed so a completed
   *  local authorize repaints the row instead of leaving it stuck on "Authorize".
   *  `granted` → fresh probe + stop; `failed`/`expired` → error phase; running
   *  out of the cap stops silently (the badge + re-probe remain the fallback). */
  const pollAuthorize = async (attempt: number) => {
    for (let i = 0; i < MAX_AUTHORIZE_POLLS; i += 1) {
      await new Promise(resolve => setTimeout(resolve, POLL_INTERVAL_MS))
      if (attemptRef.current !== attempt) return
      let state
      try {
        state = await mintStateFor(target)
      } catch (error) {
        if (stopRefusedPoll(error, attempt)) return
        continue
      }
      if (attemptRef.current !== attempt) return
      if (state.state === 'granted') {
        await endGranted(state, attempt)
        return
      }
      if (state.state === 'failed' || state.state === 'expired') {
        failMint(state)
        return
      }
    }
    // Cap reached: stop quietly. The row badge is the source of truth and the
    // user can re-probe — a spurious error here would be worse than silence.
  }

  // A caller change (a sign-in here or in another tab) means the link on screen
  // may be the previous caller's: drop it at once, before or after the authorize
  // cap, and read the feed again as the new caller, like the Connections page's
  // caller generation. The new read shows the link again only if the owner gate
  // lets this caller through.
  const awaitingFeed = phase === 'minting' || phase === 'authorize'
  useEffect(() => {
    if (!awaitingFeed) return
    const callerChanged = () => {
      const attempt = (attemptRef.current += 1)
      setOauthUrl('')
      setPhase('minting')
      void pollForUrl(attempt)
    }
    window.addEventListener(CALLER_CHANGED_EVENT, callerChanged)
    window.addEventListener(MINT_STATE_CALLER_CHANGED_EVENT, callerChanged)
    return () => {
      window.removeEventListener(CALLER_CHANGED_EVENT, callerChanged)
      window.removeEventListener(MINT_STATE_CALLER_CHANGED_EVENT, callerChanged)
    }
    // `pollForUrl` is a fresh closure every render; it reads only the row's fixed target.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [awaitingFeed])

  /** The relay's terminal dead-ends land here: an `error` phase with a real
   *  retry control, unlike the banner's inline "click Authorize" (there is no
   *  such control inside the authorize phase on this surface). */
  const onDeadEnd = (message: string) => {
    setPhase('error')
    setError(message)
    setRejectedEndpoint('')
  }

  // Once per request: the parent clears `autoStart` through `onStarted`. Deferred,
  // so an effect that is torn down and run again starts one sign-in, not a dead one.
  useEffect(() => {
    if (!autoStart) return
    const start = setTimeout(() => { onStarted?.(); void startSignIn() }, 0)
    return () => clearTimeout(start)
    // `startSignIn` and `onStarted` are fresh closures every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoStart])

  if (phase === 'idle') {
    return (
      <>
        <button
          type="button"
          onClick={() => void startSignIn()}
          className={
            again
              ? 'inline-flex items-center gap-1.5 px-3 py-1 rounded-md text-[13px] leading-5 font-semibold border border-border bg-transparent text-text cursor-pointer hover:bg-bg-hover transition-colors'
              : 'inline-flex items-center gap-1.5 px-3 py-1 rounded-md text-[13px] leading-5 font-semibold bg-accent text-accent-fg cursor-pointer hover:opacity-90 transition-opacity'
          }
        >
          <KeyRound className="lucide-inline" size={13} aria-hidden="true" />
          {i18nT(again ? 'pages.overview.mcpTab.sign_in_again' : 'pages.overview.mcpTab.sign_in')}
        </button>
        {/* A warning, not an ErrorNotice: the mint row says `granted`. */}
        {notSaved && (
          <span role="status" className="text-warn text-[12px]" data-testid="mcp-row-sign-in-not-saved">
            {i18nT('pages.connectionsPage.mint_granted_not_saved')}
          </span>
        )}
      </>
    )
  }

  if (phase === 'minting') {
    return (
      <span className="inline-flex items-center gap-1.5 text-[12px] text-warn">
        <Loader2 className="lucide-inline animate-spin motion-reduce:animate-none" size={13} aria-hidden="true" />
        <span role="status">{i18nT('pages.overview.mcpTab.sign_in_preparing')}</span>
      </span>
    )
  }

  if (phase === 'error') {
    return (
      <div className="flex flex-col gap-1.5">
        <ErrorNotice variant="inline" actionPlacement="below-on-phone" message={error} askAgent={!handoffWouldLoseEdits} handoffHint={handoffHint} />
        {rejectedEndpoint && (
          <span className="text-[12px] leading-4 text-muted">
            {i18nT('pages.connectionsPage.mint_failure_url_rejected_endpoint_detail', { endpoint: rejectedEndpoint })}{' '}
            <a
              href={OAUTH_ENDPOINT_ALLOWLIST_GUIDE_URL}
              target="_blank"
              rel="noopener noreferrer"
              className="font-medium text-accent hover:text-accent-hover"
            >
              {i18nT('pages.connectionsPage.documentation')}{' '}
              <ExternalLink className="lucide-inline" size={13} aria-hidden="true" />
            </a>
          </span>
        )}
        <button
          type="button"
          onClick={() => void startSignIn()}
          className="self-start inline-flex items-center gap-1.5 px-3 py-1 rounded-md text-[13px] leading-5 font-semibold bg-accent text-accent-fg cursor-pointer hover:opacity-90 transition-opacity"
        >
          <KeyRound className="lucide-inline" size={13} aria-hidden="true" />
          {i18nT('pages.overview.mcpTab.sign_in_again')}
        </button>
      </div>
    )
  }

  // phase === 'authorize'
  return (
    <div className="flex max-w-full flex-col gap-2">
      <a
        href={oauthUrl}
        target="_blank"
        rel="noopener noreferrer"
        className="inline-flex items-center justify-center gap-2 self-start px-3 py-1 rounded-md text-[13px] leading-5 font-semibold bg-accent text-accent-fg cursor-pointer hover:opacity-90 transition-opacity no-underline"
      >
        {i18nT('pages.overview.mcpTab.sign_in_authorize', { name: serverName })}
        <ExternalLink className="lucide-inline" size={13} aria-hidden="true" />
      </a>
      <ShownLink url={oauthUrl} testId="mcp-row-sign-in-url" />
      <OAuthRelayAffordance serverName={serverName} strings={relayStrings()} onDeadEnd={onDeadEnd} />
      {/* The row's badge is the source of truth for success, not this component:
          after the relay delivers the code (or a local authorize completes) the
          next probe repaints the row. Shown from the authorize phase onward so it
          only appears once there is a pending sign-in to reconcile. */}
      <span className="text-muted text-[12px]">
        {i18nT('pages.mcpServers.sign_in_after', { button: i18nT('pages.mcpServers.reconnect') })}
      </span>
    </div>
  )
}
