/**
 * What the buttons on the Connections page do: connect, cancel, disconnect,
 * check, hand over the last page's address, and turn a connection on or off.
 * Each action puts its own outcome on the card it belongs to.
 */
import { useQueryClient } from '@tanstack/react-query'
import { api, ApiError } from '../../api/client'
import { agentSpecNotRewritten } from '../../components/AgentSpecNotRewrittenNotice'
import { joinSentences } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import type { McpApplyChange, McpServer } from '../../types'
import { findReport, parseErrorCode } from '../../utils/errorReport'
import { onlyInAgentConfig } from '../overview/mcpServerModel'
import { saveAccessToken, type ConnectionServerRow, type ConnectionStatusRow } from './connectionsPageApi'
import { errorIndicatesProviderRejection, uninstallOnCancel, type ConnectionAction, type Feedback } from './connectionsPageCardState'
import { disconnectOutcome, notAppliedFeedback, oldTokenCopyLeftFeedback } from './connectionsPageOutcomes'
import { CONNECTION_PROVIDERS, serverForConnection, type ConnectionProvider } from './registry'
import { without, type ConnectionsPageState } from './useConnectionsPageState'

/** A step before the sign-in failed and already said so where the user is (the
 *  setup dialog), so the card behind it stays quiet. */
class StoppedInSetup extends Error {}

/** Whether what the setup dialog saved is in, and new chats follow it. */
export type SetupSaved = 'applied' | 'notApplied' | 'failed'

export function useConnectionsPageActions(page: ConnectionsPageState) {
  const queryClient = useQueryClient()
  const { locallyWaiting, oauthByServer, mintByServer, setLocallyWaiting, setDismissedOAuth, setFeedback, setBusy, probeRound, probeAll: probe } = page

  const say = (slug: string, line: Feedback) => setFeedback(current => ({ ...current, [slug]: line }))

  const run = async (
    provider: ConnectionProvider,
    action: ConnectionAction,
    operation: () => Promise<void>,
    adding = false,
  ): Promise<boolean> => {
    setBusy({ slug: provider.slug, action, adding })
    setFeedback(current => without(current, [provider.slug]))
    try {
      await operation()
      return true
    } catch (error) {
      if (error instanceof StoppedInSetup) return false
      const message = error instanceof Error ? error.message : i18nT('pages.connectionsPage.unknown_error')
      say(provider.slug, {
        kind: 'error',
        text: i18nT('pages.connectionsPage.action_failed', { error: message }),
        // Keyed on the message the API layer journaled, not the localized text
        // above, so the endpoint/status/`code` context survives into the
        // shared error surface in every locale.
        report: findReport(message),
      })
      return false
    } finally {
      setBusy(current => current?.slug === provider.slug ? null : current)
    }
  }

  /** The stored spec of a row Kiro Crew keeps itself, or null when the row is
   *  gone and the provider is added again. A 404 is a row the user wrote in
   *  their own mcp.json, which is not Kiro Crew's to rewrite, so it says where
   *  the row lives and what to change instead of "not found". */
  const readStored = async (provider: ConnectionProvider, existing: McpServer) =>
    api.mcpCustomGet(existing.name).catch(async (error: unknown) => {
      if (!(error instanceof ApiError && error.status === 404)) throw error
      // The cached inventory never goes stale on its own, so it can still
      // hold a row the user has since removed. Read it fresh here, at the
      // decision: no row left means add the provider, not repeat this 404.
      const fresh = await queryClient.fetchQuery<McpServer[]>({
        queryKey: ['mcp-servers'],
        queryFn: () => api.mcpServers(),
        staleTime: 0,
      })
      const row = serverForConnection(provider, fresh)
      if (!row) return null
      // No raw scope holds the row any more: only the rendered agent config
      // does, and a restart keeps it (the rebuild starts from that file). An
      // add now would collide with that name, so point to MCP Servers, whose
      // Remove also strips the rendered copy.
      if (onlyInAgentConfig(row)) {
        throw new Error(i18nT('pages.connectionsPage.connect_rendered_copy_only', {
          provider: provider.name,
          name: existing.name,
        }))
      }
      throw new Error(i18nT('pages.connectionsPage.connect_hand_written_row', {
        provider: provider.name,
        name: existing.name,
      }))
    })

  // Request the registry's scopes, as the warm path does: an entry written
  // without them authorizes with the provider's default grant (wider than
  // the read-only set for Google) and no longer matches the warm plan.
  const addEntry = (provider: ConnectionProvider) => {
    const scopes = provider.recommended_scopes ?? []
    return api.mcpCustomAdd(
      { [provider.slug]: scopes.length ? { url: provider.mcp_url, scopes: [...scopes] } : { url: provider.mcp_url } },
      true,
    )
  }

  /** Start a sign-in. `before` is the setup dialog's own save: it runs inside the
   *  action, so the tab the click opened stays held while it does, and it shows
   *  its own failure. */
  const connect = (
    provider: ConnectionProvider,
    { existing, before }: { existing?: McpServer; before?: () => Promise<SetupSaved> } = {},
  ) => run(provider, 'connect', async () => {
    const saved = await before?.()
    if (saved === 'failed') throw new StoppedInSetup()
    // The dialog that said so is closed now, so the card says it.
    if (saved === 'notApplied') say(provider.slug, notAppliedFeedback())
    // Snapshot the newest banner already observed for this server: anything
    // at or below this timestamp predates the attempt (same clock domain as
    // the banners themselves — see PendingConnect.sinceTs).
    const sinceTs = oauthByServer[provider.slug]?.timestamp ?? 0
    const stored = existing ? await readStored(provider, existing) : null
    if (existing && stored) {
      // Round-trip the stored spec and only overlay the url: a `{ url }`-only
      // PUT is authoritative for the OAuth hints, so it would clear configured
      // `scopes`/`clientId` (and any other stated field) on every reconnect.
      await api.mcpCustomUpdate(existing.name, { ...stored.spec, url: provider.mcp_url })
      // Editing a spec deliberately preserves the disabled flag ("editing is
      // not consent to run") — but Reconnect IS consent, so re-enable the
      // scope Kiro Crew manages. mcpToggle would write the GLOBAL mcp.json
      // (creating an empty stub for kirocrew-scoped names), so use the
      // scope-preserving apply instead.
      if (!existing.enabled) await api.mcpApply([{ name: existing.name, kirocrew: true }])
    } else {
      await addEntry(provider)
    }
    // Ask for the approval URL rather than waiting for one, and await it: a
    // rejected POST must reach `run`'s error path instead of leaving the card in
    // a waiting state no mint will ever answer. Ordered after the entry write
    // because the mint activates a one-server spec derived from it. The response
    // names the row THIS tab started, so a sibling tab's terminal state cannot be
    // mistaken for ours.
    const started = await api.connectionsMint(provider.slug)
    setDismissedOAuth(current => without(current, [provider.slug]))
    setLocallyWaiting(current => ({
      ...current,
      [provider.slug]: {
        kind: stored ? 'reconnect' : 'new',
        sinceTs,
        token: started?.token,
      },
    }))
    // Kick a real status probe so the card reflects the new entry instead of
    // dead-ending on the cached /api/mcp read.
    probe()
    await queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
  }, !existing)

  /** Sign in with an access token. The gateway checks it with the provider before
   *  it saves it, and writes the entry itself, so nothing here adds one: a list read
   *  after another tab's Disconnect would bring the connection back without its
   *  token. A refusal is thrown to the dialog that holds the typed token. */
  const connectWithToken = async (provider: ConnectionProvider, token: string): Promise<void> => {
    const saved = await saveAccessToken(provider.slug, token)
    const copyLeft = saved?.gateway_restart_required === true
    if (agentSpecNotRewritten(saved)) {
      const notApplied = notAppliedFeedback()
      say(provider.slug, copyLeft ? { ...notApplied, text: joinSentences([notApplied.text, oldTokenCopyLeftFeedback().text]) } : notApplied)
    } else if (copyLeft) say(provider.slug, oldTokenCopyLeftFeedback())
    else setFeedback(current => without(current, [provider.slug]))
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ['mcp-servers'] }),
      queryClient.invalidateQueries({ queryKey: ['connections-status'] }),
    ])
    // The failures on record are the last token's: the entry names no token, so a new
    // one alone would leave this server out of every check.
    void checkSaved(provider.slug, true).catch(() => undefined)
  }

  const disconnect = (provider: ConnectionProvider, authKind?: ConnectionStatusRow['authKind']) => run(provider, 'disconnect', async () => {
    // One call does every local thing: dispose any in-flight mint, delete the
    // stored grant artifacts when they are ours alone, forget a saved access token,
    // and remove the MCP entry. Its answer is what the card then says.
    // This was an mcpApply uninstall, which took the entry out and left a usable
    // refresh token on disk — so a later reconnect silently resumed a grant this
    // card had already told the user was gone.
    const result = await api.connectionsDisconnect(provider.slug)
    setLocallyWaiting(current => without(current, [provider.slug]))
    await queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
    // The grant feed too, mirroring the connect-completed path: a Disconnect that
    // deletes the grant but keeps the entry would otherwise leave the cached
    // grantPresent=true rendering "Connected" beside a note saying the grant is
    // gone, until the next poll.
    void queryClient.invalidateQueries({ queryKey: ['connections-status'] })
    const rows = queryClient.getQueryData<McpServer[]>(['mcp-servers']) ?? []
    say(provider.slug, disconnectOutcome(provider, result, serverForConnection(provider, rows)?.name, authKind))
  })

  /** Take a cancelled *new* connect's entry away again.
   *
   *  Cancel must NOT revoke, and this is load-bearing. A grant is keyed by
   *  ENDPOINT, not by entry, so a cancelled connect routed through the revoking
   *  endpoint would delete a grant that a user's own separately-named server at
   *  the same URL is still using — silently. Only a deliberate Disconnect revokes. */
  const removeNewEntry = (provider: ConnectionProvider, name: string) => run(provider, 'disconnect', async () => {
    await api.mcpApply([{ name, uninstall: true }])
    await queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
    void queryClient.invalidateQueries({ queryKey: ['connections-status'] })
  }, true)

  const cancel = async (provider: ConnectionProvider, server?: McpServer): Promise<boolean> => {
    const pending = locallyWaiting[provider.slug]
    // Dispose the in-flight backend mint (its kiro-cli process, loopback listener
    // and ephemeral spec) whether or not we also uninstall the config below. This
    // is what main lacked: a cancelled reconnect or stateless wait dropped only
    // the local wait and left the mint held to its TTL.
    //
    // Deliberately NOT awaited. Disposal waits on a child process shutdown, which
    // is bounded only by the gateway's shutdown timeout (~10s), and awaiting it
    // would leave Cancel un-actioned and re-clickable for that whole window. The
    // withdrawal the user asked for is local; the dispose is bookkeeping that
    // follows. Token-fenced so a stale tab cannot dispose a sibling's row, and
    // the rejection is swallowed so a gateway failure never surfaces as a Cancel
    // that did not work.
    void api.connectionsCancel(provider.slug, pending?.token).catch(() => undefined).finally(() => {
      // The dispose just changed the backend verdict, so re-fetch it rather
      // than waiting out the 30s poll.
      void queryClient.invalidateQueries({ queryKey: ['connections-status'] })
    })
    // Standard optimistic-update fence: a 30s poll already in flight was
    // fetched BEFORE the cancel, so letting it resolve after the drop below
    // would repopulate the stale awaiting_consent verdict until the
    // settlement invalidation lands. Cancel the in-flight fetch first.
    await queryClient.cancelQueries({ queryKey: ['connections-status'] })
    // Drop this provider's cached verdict NOW: the poll cached `awaiting_consent`
    // for up to 30s, and with the flow just disposed that stale entry would put
    // the card straight back into waiting-for-approval -- a Cancel that appears
    // to not work. Dropping (not fabricating a verdict) returns the card to the
    // status-not-yet-loaded behaviour until the invalidated query answers.
    queryClient.setQueryData<Record<string, ConnectionStatusRow>>(['connections-status'], current =>
      current ? without(current, [provider.slug]) : current)
    // Fence off the chat banner holding the card open (often an older
    // Authorize card for the same server), or Cancel renders the same card.
    setDismissedOAuth(current => ({
      ...current,
      [provider.slug]: oauthByServer[provider.slug]?.timestamp ?? 0,
    }))
    // The entry may not be in the cached list yet (probe still pending) —
    // fall back to the slug the connect just wrote so Cancel always undoes it.
    const removal = uninstallOnCancel(pending) ? removeNewEntry(provider, server?.name ?? provider.slug) : null
    // The wait dies with the click, unconditionally: the mint was just disposed,
    // so if the uninstall fails there is no outcome left that could ever clear
    // this flag -- leaving it set would strand the card on a waiting state with
    // no live flow behind it. Dropped in the same commit that marks the removal,
    // so an entry on its way out never shows as the user's connection.
    setLocallyWaiting(current => without(current, [provider.slug]))
    return removal ?? true
  }

  /** The server answered, but it offers no tool. */
  const sayNoTools = (provider: ConnectionProvider) => {
    // A connected-but-toolless GitLab is exactly who needs the provider-side
    // steps, so they ride along. Atlassian's note describes a pre-connect gate
    // the user already passed, so it deliberately does not.
    const gitlab = provider.slug === 'gitlab'
    say(provider.slug, {
      kind: 'warning',
      text: i18nT('pages.mcpManagement.assessment.reason_no_tools_listed'),
      detail: gitlab ? i18nT('pages.connectionsPage.prerequisite_gitlab_steps') : undefined,
      help: gitlab ? { href: provider.docs_url } : undefined,
    })
  }

  const test = (provider: ConnectionProvider) => run(provider, 'test', async () => {
    let result
    try {
      result = await api.connectionsTest(provider.slug)
    } catch (error) {
      // A single-flight refusal is a REJECTED REQUEST, so it belongs to the
      // shared error surface (`ErrorNotice`, via `Feedback.report`) rather than
      // this page's plain feedback line -- but it is named rather than left to
      // the ambiguous "action_failed" catch in `run`, because the one
      // thing the user needs is WHICH provider is holding the slot.
      if (error instanceof ApiError && error.status === 409) {
        let runningSlug = ''
        try {
          const parsed: unknown = JSON.parse(error.body)
          if (parsed && typeof parsed === 'object' && typeof (parsed as { slug?: unknown }).slug === 'string') {
            runningSlug = (parsed as { slug: string }).slug
          }
        } catch { /* malformed body — fall back to this provider's name below */ }
        const runningProvider = CONNECTION_PROVIDERS.find(candidate => candidate.slug === runningSlug)?.name
          ?? provider.name
        say(provider.slug, {
          kind: 'error',
          text: i18nT('pages.connectionsPage.test_in_flight', { provider: runningProvider }),
          // Keyed on the message the API layer journaled, as in `run`. A miss is
          // tolerated: `kind: 'error'` is what routes this to the shared surface.
          report: findReport(error.message),
        })
        return
      }
      throw error
    }
    if (result.verdict === 'usable') {
      say(provider.slug, { kind: 'success', text: i18nT('pages.connectionsPage.connection_healthy') })
      // The list's own probe follows, so "Checked" and the tools say it too.
      probe()
      return
    }
    if (result.verdict === 'no_tools') {
      sayNoTools(provider)
      return
    }
    throw new Error(i18nT('pages.connectionsPage.test_failed'))
  })

  /** Check one server with what is saved, and show its answer. A server that is no
   *  longer checked after repeated failures is released first. */
  const checkSaved = async (name: string, release: boolean) => {
    if (release) await api.mcpResetProbeFailures(name)
    const round = probeRound.current()
    const row = await api.mcpProbeOne(name)
    probeRound.writeOne(row, round)
    return row
  }

  /** Check a token connection again with the token that is saved. */
  const retry = (provider: ConnectionProvider, server: ConnectionServerRow) => run(provider, 'test', async () => {
    const row = await checkSaved(server.name, server.probeFailing === true)
    if (row.status === 'ok' && row.tools?.length === 0) sayNoTools(provider)
    else if (row.status === 'ok') say(provider.slug, { kind: 'success', text: i18nT('pages.connectionsPage.connection_healthy') })
    // A refused token is no failed check: the card now asks for another one.
    else if (row.status === 'error' && !errorIndicatesProviderRejection(row.error)) throw new Error(row.error || i18nT('pages.connectionsPage.test_failed'))
  })

  const relay = (provider: ConnectionProvider, returnAddress: string, minted: boolean) => run(provider, 'relay', async () => {
    try {
      await api.mcpOAuthRelay(provider.slug, returnAddress)
    } catch (error) {
      // A spent approval can never take this address. Resolve rather than
      // throw: the card clears its field only on a resolved relay.
      if (error instanceof ApiError && parseErrorCode(error.body) === 'approval_superseded') {
        say(provider.slug, {
          kind: 'error',
          text: i18nT('pages.connectionsPage.approval_superseded'),
          report: findReport(error.message),
        })
        return
      }
      throw error
    }
    say(provider.slug, { kind: 'success', text: i18nT('pages.connectionsPage.return_address_delivered') })
    // The line above promises a verdict. A mint's verdict reaches the card only through
    // this tab's wait, which a reload loses, so hold one when the card's URL was the
    // mint's. A chat banner's sign-in needs none: the banner is patched in place with
    // its own verdict, which a wait would fence off.
    const mint = mintByServer[provider.slug]
    if (minted && mint) {
      setLocallyWaiting(current => current[provider.slug] ? current : {
        ...current,
        [provider.slug]: {
          kind: 'reconnect',
          sinceTs: oauthByServer[provider.slug]?.timestamp ?? 0,
          token: mint.token,
        },
      })
    }
    await queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
  })

  /** Turn a connection on or off for one place its tools can reach. Only that place
   *  is sent, and the gateway keeps every other one as it is now: this page's copy of
   *  them can be older than a change made in another tab. False when the change is
   *  saved but the agent config did not follow it. */
  const setPresence = async (server: McpServer, scope: 'kirocrew' | 'kiroGlobal', on: boolean): Promise<boolean> => {
    const change: McpApplyChange = { name: server.name }
    change[scope] = on
    // Also after a refusal, which says that the list shown is out of date.
    const applied = await api.mcpApply([change])
      .finally(() => queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })) as { rebuild?: { ok?: boolean } } | undefined
    if (on) probe()
    return applied?.rebuild?.ok !== false
  }

  return { connect, connectWithToken, disconnect, cancel, test, retry, relay, setPresence }
}

export type ConnectionsPageActions = ReturnType<typeof useConnectionsPageActions>
