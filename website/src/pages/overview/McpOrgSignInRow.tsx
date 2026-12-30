import { useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Building2, ExternalLink } from 'lucide-react'
import { Link, useInRouterContext } from 'react-router-dom'

import { api } from '../../api/client'
import type { McpOrgSignIn } from '../../api/client/mcp'
import { apiErrorCode } from '../../api/apiError'
import { reportForError, type ErrorReport } from '../../utils/errorReport'
import { i18nT } from '../../i18n/t'
import ErrorNotice from '../../components/ErrorNotice'
import ShownLink from '../../components/ShownLink'
import { Badge, Btn, Input } from '../../components/ui'
import { useConfirm } from '../../components/ConfirmDialog'
import { settingsPath } from '../../components/settingsPath'
import { useMcpHandoffHint, useMcpHandoffWouldLoseEdits } from '../connections/mcpStagedEditsContext'
import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'
import { isRelayedPane } from '../../lib/basePath'

const QUERY_KEY = ['mcp-org-sign-in']
const SMALL = 'px-2 py-0.5 text-[12px] leading-5'

/**
 * The organization sign-in row at the top of MCP Servers (KAS Enterprise-Managed
 * Authorization). Servers that get their token from the organization's sign-in
 * need one sign-in per gateway; this row sets up the organization (the
 * `identityProvider` block of the Kiro-global `mcp.json`) and signs in and out.
 * The sign-in runs on the gateway: the link opens the organization's page, which
 * must be finished in a browser on the gateway's computer, and the row turns
 * Signed in once the gateway has the sign-in. A sign-out reaches new chats;
 * chats already open keep the sign-in until they restart. The row says both. With no
 * organization set up it offers Set up.
 */
export default function McpOrgSignInRow() {
  const routed = useInRouterContext()
  const queryClient = useQueryClient()
  const { data, error: loadError, refetch, isFetching } = useQuery<McpOrgSignIn>({
    queryKey: QUERY_KEY,
    queryFn: () => api.mcpOrgSignInStatus(),
    // While a sign-in runs the row waits on the gateway. Another tab (or the
    // gateway) can change the saved sign-in, so the row is read again whenever it
    // is shown or the window regains focus, rather than kept as fresh forever.
    refetchInterval: query => (query.state.data?.state === 'signing_in' ? 2000 : false),
    staleTime: 0,
    refetchOnMount: 'always',
    refetchOnWindowFocus: true,
  })
  const [setupOpen, setSetupOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [report, setReport] = useState<ErrorReport | undefined>(undefined)
  const { confirm, confirmDialog } = useConfirm()
  // The hand-off opens a chat, which would drop the MCP list's unapplied edits.
  const handoffWouldLoseEdits = useMcpHandoffWouldLoseEdits()
  const handoffHint = useMcpHandoffHint()

  // A read that failed says so, with a retry, whether or not an older row is
  // still drawn: that row may be stale. No hand-off while the setup form is open,
  // since its typed fields are saved nowhere and opening a chat would drop them.
  const loadNotice = loadError ? (
    <ErrorNotice
      testId="mcp-org-sign-in-load-error"
      message={i18nT('pages.overview.mcpTab.org_load_failed')}
      report={reportForError(loadError)}
      askAgent={!setupOpen && !handoffWouldLoseEdits}
      handoffHint={handoffHint}
      actions={(
        <Btn type="button" className={SMALL} busy={isFetching} onClick={() => void refetch()}>
          {i18nT('pages.overview.mcpTab.org_retry')}
        </Btn>
      )}
    />
  ) : null
  if (!data) {
    return loadNotice ? <div className="mb-3" data-testid="mcp-org-sign-in">{loadNotice}</div> : null
  }
  const state = data.state
  if (state === 'not_configured' && !setupOpen) {
    return (
      <div className="mb-3 flex flex-col gap-1.5" data-testid="mcp-org-sign-in">
        {loadNotice}
        <div className="flex flex-wrap items-center gap-2 text-[12px] text-muted">
          <Building2 className="lucide-inline" size={13} aria-hidden="true" />
          <span>{i18nT('pages.overview.mcpTab.org_title')}:</span>
          <Btn type="button" className={SMALL} onClick={() => setSetupOpen(true)}>
            {i18nT('pages.overview.mcpTab.org_set_up')}
          </Btn>
        </div>
      </div>
    )
  }

  const run = async (action: () => Promise<McpOrgSignIn>) => {
    setBusy(true)
    setError(null)
    try {
      const next = await action()
      // A read started before the action would land after it and overwrite its answer.
      await queryClient.cancelQueries({ queryKey: QUERY_KEY })
      queryClient.setQueryData(QUERY_KEY, next)
    } catch (e) {
      setReport(reportForError(e))
      // apiErrorCode answers '' when the refusal names no code.
      setError(apiErrorCode(e) || 'failed')
      // Another organization was set up since this row was drawn: show that one,
      // and close a setup form filled from the old one so it reopens on it.
      if (apiErrorCode(e) === 'org_changed') {
        setSetupOpen(false)
        void queryClient.invalidateQueries({ queryKey: QUERY_KEY })
      }
    } finally {
      setBusy(false)
    }
  }
  const host = data.host || data.issuer || ''
  const who = data.name ? `${data.name} (${host})` : host
  const label = {
    invalid_config: i18nT('pages.overview.mcpTab.org_invalid'),
    unavailable: i18nT('pages.overview.mcpTab.org_unavailable'),
    needs_kas: i18nT('pages.overview.mcpTab.org_needs_kas'),
    signed_out: i18nT('pages.overview.mcpTab.org_signed_out'),
    signing_in: i18nT('pages.overview.mcpTab.org_signing_in'),
    signed_in: i18nT('pages.overview.mcpTab.org_signed_in'),
    not_configured: '',
  }[state]
  const variant = state === 'signed_in' ? 'ok' : state === 'signed_out' || state === 'invalid_config' ? 'warn' : 'muted'
  const shown = { issuer: data.issuer ?? '', clientId: data.clientId ?? '' }

  return (
    <div className="mb-3 flex flex-col gap-1.5 text-[12px]" data-testid="mcp-org-sign-in">
      {confirmDialog}
      {loadNotice}
      <div className="flex flex-wrap items-center gap-1.5">
        <Building2 className="lucide-inline text-muted" size={13} aria-hidden="true" />
        <span className="text-muted">{i18nT('pages.overview.mcpTab.org_title')}:</span>
        {who && <span className="text-text">{who}</span>}
        {label && <Badge variant={variant} className="font-body" data-testid="mcp-org-sign-in-state">{label}</Badge>}
        {/* Saving MCP sign-ins is a Settings → Connections switch: the row leads there. */}
        {state === 'unavailable' && routed && (
          <Link to={settingsPath({ tab: 'connections' })} className="underline hover:text-accent transition-colors" data-testid="mcp-org-sign-in-saving-link">
            {i18nT('pages.overview.mcpTab.sign_in_saving_turn_on')}
          </Link>
        )}
        {/* Only a Kiro Agent engine signs in: the row leads to where chats pick their engine. */}
        {state === 'needs_kas' && routed && (
          <Link to={settingsPath({ tab: 'chat' })} className="underline hover:text-accent transition-colors" data-testid="mcp-org-sign-in-needs-kas-link">
            {i18nT('pages.overview.mcpTab.org_needs_kas_open')}
          </Link>
        )}
        {/* The actions are their own group: at most two buttons. */}
        <span className="flex items-center gap-1.5" data-testid="mcp-org-sign-in-actions">
          {state === 'signed_out' && (
            <Btn type="button" primary className={SMALL} busy={busy} onClick={() => void run(() => api.mcpOrgSignInStart(shown.issuer, shown.clientId))}>
              {i18nT('pages.overview.mcpTab.org_sign_in', { host })}
            </Btn>
          )}
          {(state === 'signed_in' || state === 'signing_in') && (
            <Btn
              type="button"
              danger={state === 'signed_in'}
              className={SMALL}
              busy={busy}
              onClick={() => {
                if (state === 'signing_in') {
                  void run(() => api.mcpOrgSignInCancel(shown.issuer, shown.clientId, data.attempt ?? ''))
                  return
                }
                void confirm({
                  title: i18nT('pages.overview.mcpTab.org_sign_out_confirm', { host }),
                  body: i18nT('pages.overview.mcpTab.org_sign_out_body'),
                  confirmLabel: i18nT('pages.overview.mcpTab.org_sign_out'),
                  danger: true,
                }).then(ok => {
                  if (ok) void run(() => api.mcpOrgSignInSignOut(shown.issuer, shown.clientId))
                })
              }}
            >
              {i18nT(state === 'signed_in' ? 'pages.overview.mcpTab.org_sign_out' : 'pages.overview.mcpTab.org_cancel')}
            </Btn>
          )}
          {!setupOpen && state !== 'signing_in' && (
            <Btn type="button" className={SMALL} onClick={() => setSetupOpen(true)}>
              {i18nT('pages.overview.mcpTab.org_edit')}
            </Btn>
          )}
        </span>
      </div>
      {state === 'signing_in' && data.oauthUrl && (
        <div className="flex flex-col gap-1 ml-5">
          <a
            href={data.oauthUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-2 self-start px-3 py-1 rounded-md text-[13px] leading-5 font-semibold bg-accent text-accent-fg hover:opacity-90 no-underline"
          >
            {i18nT('pages.overview.mcpTab.org_open_sign_in', { host })}
            <ExternalLink className="lucide-inline" size={13} aria-hidden="true" />
          </a>
          <ShownLink url={data.oauthUrl} testId="mcp-org-sign-in-url" />
        </div>
      )}
      {/* No hand-off while the setup form is open: its typed fields are not saved
          anywhere, and opening a chat would drop them. */}
      {state === 'signed_out' && data.reason && (
        <ErrorNotice
          variant="inline"
          className="ml-5"
          testId="mcp-org-sign-in-ended"
          message={i18nT('pages.overview.mcpTab.org_ended')}
          askAgent={!setupOpen && !handoffWouldLoseEdits}
          handoffHint={handoffHint}
        />
      )}
      {/* The engine's callback listens on the gateway host, so a browser elsewhere cannot finish it. */}
      {(state === 'signed_out' || state === 'signing_in') && (
        <span className="ml-5 text-muted" data-testid="mcp-org-browser-hint">{i18nT('pages.overview.mcpTab.org_browser_hint')}</span>
      )}
      {/* No hand-off while the setup form is open, as above. */}
      {error && (
        <ErrorNotice
          variant="inline"
          testId="mcp-org-sign-in-error"
          askAgent={!setupOpen && !handoffWouldLoseEdits}
          handoffHint={handoffHint}
          message={i18nT(error === 'issuer_invalid' || error === 'client_id_invalid' || error === 'name_invalid'
            ? 'pages.overview.mcpTab.org_setup_invalid'
            : error === 'org_previous_sign_in_kept'
              ? 'pages.overview.mcpTab.org_previous_sign_in_kept'
              : 'pages.overview.mcpTab.org_error')}
          report={report}
        />
      )}
      {setupOpen && (
        <OrgSetupForm
          initial={data}
          busy={busy}
          onCancel={() => setSetupOpen(false)}
          onSave={(issuer, clientId, name, was) => void run(async () => {
            const next = await api.mcpOrgSignInSetup(issuer, clientId, name, was)
            setSetupOpen(false)
            return next
          })}
        />
      )}
    </div>
  )
}

/** The organization's issuer URL, client ID and display name, written to `mcp.json`. */
function OrgSetupForm({ initial, busy, onCancel, onSave }: {
  initial: McpOrgSignIn
  busy: boolean
  onCancel: () => void
  onSave: (issuer: string, clientId: string, name: string | undefined, was: { issuer: string; clientId: string }) => void
}) {
  // The setup the fields were filled from, fixed when the form opens: a later read
  // of the row (another tab saved) must not vouch for these stale fields.
  const [was] = useState(() => ({ issuer: initial.issuer ?? '', clientId: initial.clientId ?? '' }))
  const [wasName] = useState(() => initial.name ?? '')
  const issuerRef = useRef<HTMLInputElement>(null)
  const clientRef = useRef<HTMLInputElement>(null)
  const nameRef = useRef<HTMLInputElement>(null)
  return (
    <form
      className="ml-5 flex flex-col gap-1.5 max-w-[480px]"
      data-testid="mcp-org-setup"
      onSubmit={e => {
        e.preventDefault()
        const issuer = issuerRef.current?.value ?? ''
        const name = nameRef.current?.value ?? ''
        // An untouched name under the same issuer is left out, so the stored one
        // stays as the file has it: another tab may have renamed it since.
        onSave(issuer, clientRef.current?.value ?? '', name === wasName && issuer === was.issuer ? undefined : name, was)
      }}
    >
      <label className="flex flex-col gap-0.5">
        <span className="text-muted">{i18nT('pages.overview.mcpTab.org_issuer')}</span>
        <Input ref={issuerRef} type="url" required maxLength={2048} placeholder="https://" defaultValue={initial.issuer ?? ''} />
      </label>
      <label className="flex flex-col gap-0.5">
        <span className="text-muted">{i18nT('pages.overview.mcpTab.org_client_id')}</span>
        <Input ref={clientRef} required maxLength={200} defaultValue={initial.clientId ?? ''} />
      </label>
      <label className="flex flex-col gap-0.5">
        <span className="text-muted">{i18nT('pages.overview.mcpTab.org_name')}</span>
        <Input ref={nameRef} maxLength={200} defaultValue={initial.name ?? ''} />
      </label>
      <span className="flex gap-2">
        <Btn type="submit" primary className={SMALL} busy={busy}>{i18nT('pages.overview.mcpTab.org_save')}</Btn>
        <Btn type="button" className={SMALL} disabled={busy} onClick={onCancel}>{i18nT('pages.overview.mcpTab.org_cancel')}</Btn>
      </span>
    </form>
  )
}

/**
 * The row where MCP Servers draws it: not for a Shared Crew teammate (every
 * org sign-in route is the owner's), and not in a relayed pane, where the relay
 * refuses its status read as a credential route.
 */
export function McpOrgSignInSlot() {
  const held = useOwnerOnlyAction('mcp_org_sign_in.manage')
  if (held || isRelayedPane()) return null
  return <McpOrgSignInRow />
}
