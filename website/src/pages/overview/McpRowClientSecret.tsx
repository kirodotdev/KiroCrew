import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'
import { useCallback, useEffect, useRef, useState } from 'react'
import { KeyRound } from 'lucide-react'

import { api } from '../../api/client'
import { apiErrorCode } from '../../api/apiError'
import { reportForError, type ErrorReport } from '../../utils/errorReport'
import { queryClient } from '../../api/queryClient'
import { i18nT } from '../../i18n/t'
import InfoTip from '../../components/InfoTip'
import type { McpServer } from '../../types'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn, Input } from '../../components/ui'
import { useConfirm } from '../../components/ConfirmDialog'
import { useSidePanelLeaveGuard } from '../../components/SidePanelLayout'

export { CLIENT_SECRET_SERVER_PARAM, clientSecretHref } from './mcpClientSecretLink'

/**
 * The rows holding a typed, unsaved secret, and the `onDraftChange` that keeps it.
 * A list keeps those rows shown whatever it filters on: hiding one would unmount
 * its field and drop the secret.
 */
export function useSecretDrafts(): [ReadonlySet<string>, (name: string, drafting: boolean) => void] {
  const [drafts, setDrafts] = useState<ReadonlySet<string>>(() => new Set())
  const onDraftChange = useCallback((name: string, drafting: boolean) => {
    setDrafts(prev => {
      if (prev.has(name) === drafting) return prev
      const next = new Set(prev)
      if (drafting) next.add(name)
      else next.delete(name)
      return next
    })
  }, [])
  return [drafts, onDraftChange]
}

const SMALL = 'px-2 py-0.5 text-[12px] leading-5'

/**
 * The OAuth client secret line of a remote MCP server row whose entry names an
 * `oauth.clientId` (`clientSecret` on the row). The secret is typed into a
 * masked field and sent once to the gateway, which keeps it in Crew's encrypted
 * MCP sign-in vault, never in `mcp.json`; nothing reads it back, so the row
 * says only whether one is saved. A secret in the server's own config wins and
 * is named as such, with no field. A new chat hands the saved secret to the
 * engine. Where no session would read a saved secret (`unavailable`: MCP
 * sign-in saving is off) the row says why and offers no field.
 */
/** *linked*: the page was opened from a link to this row (`?server=`), so its field opens. */
export default function McpRowClientSecret({ server, linked = false, onDraftChange }: {
  server: McpServer
  linked?: boolean
  /** Told when this row starts or stops holding a typed, unsaved secret. */
  onDraftChange?: (name: string, drafting: boolean) => void
}) {
  const [editing, setEditing] = useState(linked && server.clientSecret === 'none')
  // Uncontrolled on purpose: a controlled input mirrors its value into the DOM
  // `value` attribute, where anything that serializes the page would read it.
  const [hasValue, setHasValue] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<'save' | 'remove' | 'changed' | null>(null)
  // The failed request's journal entry, so Ask the agent carries its endpoint and code.
  const [report, setReport] = useState<ErrorReport | undefined>(undefined)
  const held = useOwnerOnlyAction('saved_credentials.write')
  const rootRef = useRef<HTMLSpanElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  // The OAuth client the open field was opened for: a Save names it, and a row
  // redrawn for another client drops the draft rather than send it there.
  const draftTarget = useRef(server.clientSecretTarget ?? '')
  const target = server.clientSecretTarget ?? ''
  const offersField = server.clientSecret === 'none' || server.clientSecret === 'vault'

  // A linked row is brought into view once, and its field focused when it opens.
  useEffect(() => {
    if (linked) rootRef.current?.scrollIntoView?.({ block: 'center' })
  }, [linked])
  useEffect(() => {
    if (linked && editing) inputRef.current?.focus()
  }, [linked, editing])

  // A typed, unsaved secret keeps its row listed (``onDraftChange``) until it is
  // saved or dropped, through its Save too: a failed save keeps the draft to
  // retry. Leaving it (a sidebar link, another row's Ask the agent) asks first,
  // since the field cannot be refilled; while its Save is on its way it does not,
  // since leaving cannot stop that save.
  const { confirm, confirmDialog } = useConfirm()
  const drafting = editing && hasValue
  const discardable = drafting && !busy
  useEffect(() => {
    onDraftChange?.(server.name, drafting)
  }, [onDraftChange, server.name, drafting])
  useEffect(() => () => onDraftChange?.(server.name, false), [onDraftChange, server.name])
  // One registration for the Customize tabs and the app shell alike.
  useSidePanelLeaveGuard(resume => {
    if (!discardable) return true
    void confirm({
      title: i18nT('pages.overview.mcpTab.client_secret_discard'),
      confirmLabel: i18nT('pages.overview.mcpTab.client_secret_discard_confirm'),
    }).then(ok => {
      if (!ok) return
      if (inputRef.current) inputRef.current.value = ''
      setHasValue(false)
      setEditing(false)
      resume?.()
    })
    return false
  }, discardable, true)

  // A row redrawn for another client, or one that no longer offers the field (its
  // config now names a secret, or saving went off), closes the draft: the field is
  // gone, so a draft left open would hold the page for a secret nobody can see.
  useEffect(() => {
    if (!editing) return
    const moved = target !== draftTarget.current
    if (!moved && offersField) return
    if (inputRef.current) inputRef.current.value = ''
    setHasValue(false)
    setEditing(false)
    if (!moved) return
    // The row's own redraw, not a request: no earlier failure explains it.
    setReport(undefined)
    setError('changed')
  }, [editing, target, offersField])

  if (!server.clientSecret) return null
  const inputId = `mcp-client-secret-${encodeURIComponent(server.name)}`

  const reset = () => {
    if (inputRef.current) inputRef.current.value = ''
    setHasValue(false)
  }
  const done = async () => {
    reset()
    setEditing(false)
    await queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
  }
  // The server's OAuth client changed in config since the row was drawn: no
  // retry with this row can land, so the row is redrawn for the new client.
  const failed = async (e: unknown, action: 'save' | 'remove') => {
    setReport(reportForError(e))
    if (apiErrorCode(e) !== 'target_changed') {
      setError(action)
      return
    }
    reset()
    setEditing(false)
    setError('changed')
    await queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
  }
  const save = async () => {
    const value = inputRef.current?.value ?? ''
    if (!value) return
    setBusy(true)
    setError(null)
    try {
      await api.mcpClientSecretSet(server.name, draftTarget.current, value)
      await done()
    } catch (e) {
      await failed(e, 'save')
    } finally {
      setBusy(false)
    }
  }
  const remove = async () => {
    setBusy(true)
    setError(null)
    try {
      await api.mcpClientSecretClear(server.name, server.clientSecretTarget ?? '')
      await done()
    } catch (e) {
      await failed(e, 'remove')
    } finally {
      setBusy(false)
    }
  }

  const unavailable = server.clientSecret === 'unavailable'
  const state = server.clientSecret === 'config'
    ? i18nT('pages.overview.mcpTab.client_secret_config')
    : server.clientSecret === 'vault'
      ? i18nT('pages.overview.mcpTab.client_secret_saved')
      : unavailable
        ? i18nT('pages.overview.mcpTab.client_secret_unavailable_storage_off')
        : server.clientSecretRequired
          ? i18nT('pages.overview.mcpTab.client_secret_none_required')
          // A public client (PKCE) needs no secret, so an empty field is not missing setup.
          : i18nT('pages.overview.mcpTab.client_secret_none')

  return (
    <span ref={rootRef} className="flex flex-col items-start gap-1 mt-1 text-[12px]" data-testid="mcp-client-secret">
      {confirmDialog}
      <span className="inline-flex flex-wrap items-center gap-1.5">
        <span>
          <KeyRound className="lucide-inline text-muted mr-1.5" size={12} aria-hidden="true" />
          <span className="text-muted">{i18nT('pages.overview.mcpTab.client_secret_label')}:</span>{' '}
          <span className={server.clientSecret === 'none' ? (server.clientSecretRequired ? 'text-warn' : 'text-muted') : unavailable ? 'text-muted' : 'text-text'} data-testid="mcp-client-secret-state">{state}</span>
        </span>
        {offersField && !held && !editing && (
          <Btn type="button" className={SMALL} busy={busy} onClick={() => { setError(null); draftTarget.current = target; setEditing(true) }}>
            {i18nT(server.clientSecret === 'vault' ? 'pages.overview.mcpTab.client_secret_replace' : 'pages.overview.mcpTab.client_secret_add')}
          </Btn>
        )}
        {server.clientSecret === 'vault' && !held && !editing && (
          <Btn
            type="button"
            danger
            className={SMALL}
            busy={busy}
            onClick={() => {
              // The secret is never read back, so a removal cannot be undone.
              void confirm({
                title: i18nT('pages.overview.mcpTab.client_secret_remove_title', { name: server.name }),
                body: i18nT('pages.overview.mcpTab.client_secret_remove_body'),
                confirmLabel: i18nT('pages.overview.mcpTab.client_secret_remove'),
              }).then(ok => { if (ok) void remove() })
            }}
          >
            {i18nT('pages.overview.mcpTab.client_secret_remove')}
          </Btn>
        )}
      </span>
      {held && offersField && (
        <span className="text-muted" data-testid="mcp-client-secret-owner-only">{i18nT('sharedCrew.owner_only')}</span>
      )}
      {editing && offersField && !held && (
        <form
          className="flex flex-wrap items-center gap-1.5"
          onSubmit={e => { e.preventDefault(); void save() }}
        >
          <Input
            ref={inputRef}
            id={inputId}
            aria-label={i18nT('pages.overview.mcpTab.client_secret_input_label', { name: server.name })}
            type="password"
            autoComplete="off"
            spellCheck={false}
            maxLength={4096}
            // Read-only while a save runs, so what it sends is what the field shows.
            readOnly={busy}
            onChange={e => setHasValue(e.target.value !== '')}
            className="w-[220px] flex-none px-2 py-0.5 text-[12px]"
            data-testid="mcp-client-secret-input"
          />
          <Btn type="submit" primary className={SMALL} busy={busy} disabled={!hasValue}>{i18nT('pages.overview.mcpTab.client_secret_save')}</Btn>
          <Btn type="button" className={SMALL} busy={busy} onClick={() => { reset(); setEditing(false); setError(null) }}>
            {i18nT('pages.overview.mcpTab.client_secret_cancel')}
          </Btn>
        </form>
      )}
      {editing && offersField && !held && (
        <span className="inline-flex items-center gap-1 text-muted">
          {i18nT('pages.overview.mcpTab.client_secret_hint')}
          <InfoTip text={i18nT('pages.overview.mcpTab.client_secret_hint_storage')} />
        </span>
      )}
      {error === 'changed' && (
        <ErrorNotice
          variant="inline"
          message={i18nT('pages.overview.mcpTab.client_secret_target_changed')}
          askAgent
          report={report}
          testId="mcp-client-secret-error"
        />
      )}
      {/* No hand-off: the field still holds the typed, unsaved secret, and a
          hand-off chat would carry the page's context away from it. */}
      {error === 'save' && (
        <ErrorNotice variant="inline" message={i18nT('pages.overview.mcpTab.client_secret_save_failed')} testId="mcp-client-secret-error" />
      )}
      {/* Hands off only while no field is open: opening one clears the error. */}
      {error === 'remove' && !editing && (
        <ErrorNotice variant="inline" message={i18nT('pages.overview.mcpTab.client_secret_remove_failed')} askAgent report={report} testId="mcp-client-secret-error" />
      )}
    </span>
  )
}
