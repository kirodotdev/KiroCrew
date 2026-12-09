/**
 * McpCustomServerModal — add custom MCP servers and edit installed specs
 * as raw JSON.
 *
 * JSON-first by design: the mcp.json entry IS the interface people copy
 * from READMEs, so the modal is a validating editor for it rather than a
 * bespoke form. Add mode accepts a full {"mcpServers": {...}} block, a
 * {name: spec} map, or a single bare spec (with the name given in the
 * Name field). Edit mode loads the server's FULL spec (including env)
 * from GET /api/mcp/custom/{name} and saves via PUT — the enabled state
 * is never changed by an edit.
 *
 * Consent: added servers land disabled unless "Enable immediately" is
 * ticked — the tick is the consent act (same stance as registry installs).
 */
import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Trans } from 'react-i18next'
import { AlertTriangle, Check, Loader2 } from 'lucide-react'
import { api, ApiError } from '../api/client'
import Modal from './Modal'
import ErrorNotice from './ErrorNotice'
import AgentSpecNotRewrittenNotice, { agentSpecNotRewritten } from './AgentSpecNotRewrittenNotice'
import { Btn } from './ui'
import type { McpCustomSpec } from '../types'

import { i18nT } from '../i18n/t'
import { guideAnchor, maybe } from '../uiLocations/targetRegistry'
import { reportForError } from '../utils/errorReport'
interface Props {
  open: boolean
  onClose: () => void
  /** When set, the modal edits this installed server instead of adding. */
  editName?: string | null
  /** Whether the not-applied notice may offer the agent hand-off; the host turns it
   *  off while it holds unsaved state the hand-off's navigation would discard. */
  askAgent?: boolean
}

/** Result of client-side parsing of the pasted JSON. */
type ParseOutcome =
  | { ok: true; servers: Record<string, McpCustomSpec>; needsName: false }
  | { ok: true; servers: Record<string, McpCustomSpec>; needsName: true }
  | { ok: false; error: string }

/** True when the object looks like ONE server spec rather than a name map. */
function looksLikeSpec(obj: Record<string, unknown>): boolean {
  return typeof obj.command === 'string' || typeof obj.url === 'string'
}

/**
 * Normalize pasted JSON into a {name: spec} map. Accepted shapes:
 * {"mcpServers": {...}} (README convention), a bare {name: spec} map, or
 * a single spec object — which needs the Name field (needsName: true).
 */
export function parseCustomJson(text: string, nameForBareSpec: string): ParseOutcome {
  let parsed: unknown
  try {
    parsed = JSON.parse(text)
  } catch (e) {
    return { ok: false, error: `Not valid JSON: ${e instanceof Error ? e.message : String(e)}` }
  }
  if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return { ok: false, error: i18nT('components.mcpCustomServerModal.expected_a_json_object') }
  }
  const obj = parsed as Record<string, unknown>

  const block = obj.mcpServers
  if (block !== undefined) {
    if (block === null || typeof block !== 'object' || Array.isArray(block)) {
      return { ok: false, error: i18nT('components.mcpCustomServerModal.mcpservers_must_be_an_object') }
    }
    const servers = block as Record<string, McpCustomSpec>
    if (Object.keys(servers).length === 0) return { ok: false, error: i18nT('components.mcpCustomServerModal.mcpservers_is_empty') }
    return { ok: true, servers, needsName: false }
  }

  if (looksLikeSpec(obj)) {
    const name = nameForBareSpec.trim()
    if (!name) return { ok: true, servers: {}, needsName: true }
    return { ok: true, servers: { [name]: obj as McpCustomSpec }, needsName: true }
  }

  if (Object.keys(obj).length === 0) return { ok: false, error: i18nT('components.mcpCustomServerModal.expected_a_json_object') }
  return { ok: true, servers: obj as Record<string, McpCustomSpec>, needsName: false }
}

/** One-line human summary of a spec for the preview list. */
function specSummary(spec: McpCustomSpec): string {
  if (typeof spec?.url === 'string') return spec.url
  const parts = [spec?.command, ...(Array.isArray(spec?.args) ? spec.args : [])]
  return parts.filter(Boolean).join(' ') || '(invalid spec)'
}

/** Textarea placeholder showing the shape of an `mcpServers` config block.
 *  A CODE SAMPLE, not prose — never translated, so it is built from data
 *  rather than written as display text. Every token is a protocol key
 *  (`mcpServers`, `command`, `args`, `env`, `url`, `headers`), an executable
 *  name (`npx`), a package specifier, an env-var name, or an HTTP header
 *  name, and the rendered JSON must stay valid for the user to paste back.
 *  `my-server` / `my-remote` are illustrative server ids, in the same class:
 *  the user replaces them with their own. */
const PLACEHOLDER = JSON.stringify(
  {
    mcpServers: {
      'my-server': {
        command: 'npx',
        args: ['-y', '@example/mcp-server'],
        env: { API_KEY: '' },
      },
      'my-remote': {
        url: 'https://example.com/mcp',
        headers: { Authorization: 'Bearer ' },
      },
    },
  },
  null,
  2,
)

export default function McpCustomServerModal({ open, onClose, editName, askAgent = true }: Props) {
  const queryClient = useQueryClient()
  const editing = !!editName
  const [text, setText] = useState('')
  const [bareName, setBareName] = useState('')
  const [enableNow, setEnableNow] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)
  // The save landed but the agent spec did not follow: stay open to say so.
  const [notApplied, setNotApplied] = useState(false)

  // Reset per open so a reopened modal never carries stale state.
  useEffect(() => {
    if (open) {
      setText('')
      setBareName('')
      setEnableNow(false)
      setSubmitError(null)
      setNotApplied(false)
    }
  }, [open, editName])

  // Edit mode: prefill from the FULL spec (the list endpoint omits env —
  // prefilling from it would silently drop the user's env vars on save).
  const specQuery = useQuery({
    queryKey: ['mcp-custom-spec', editName],
    queryFn: () => api.mcpCustomGet(editName!),
    enabled: open && editing,
    staleTime: 0,
    gcTime: 0,
  })
  const loadedText = specQuery.data ? JSON.stringify(specQuery.data.spec, null, 2) : ''
  useEffect(() => {
    if (open && editing && specQuery.data) {
      setText(loadedText)
    }
  }, [open, editing, specQuery.data, loadedText])

  const parsed = useMemo<ParseOutcome | null>(() => {
    if (!text.trim()) return null
    if (editing) {
      // Edit mode expects exactly one bare spec.
      try {
        const spec = JSON.parse(text)
        if (spec === null || typeof spec !== 'object' || Array.isArray(spec)) {
          return { ok: false, error: i18nT('components.mcpCustomServerModal.expected_a_json_object') }
        }
        return { ok: true, servers: { [editName!]: spec as McpCustomSpec }, needsName: false }
      } catch (e) {
        return { ok: false, error: `Not valid JSON: ${e instanceof Error ? e.message : String(e)}` }
      }
    }
    return parseCustomJson(text, bareName)
  }, [text, bareName, editing, editName])

  const previewNames = parsed?.ok ? Object.keys(parsed.servers) : []
  const waitingForName = !!parsed?.ok && parsed.needsName && previewNames.length === 0
  const canSubmit = !!parsed?.ok && previewNames.length > 0

  const addMutation = useMutation({
    mutationFn: () => api.mcpCustomAdd(parsed!.ok ? parsed!.servers : {}, enableNow),
    onSuccess: (r) => {
      queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
      // MCP Management (#24920) now shares the MCP Servers panel and reads its
      // own ['mcpGatewayServers'] under staleTime: Infinity, so without this a
      // newly installed server has no Management row or stub control until a
      // reload. Same for the edit path below.
      queryClient.invalidateQueries({ queryKey: ['mcpGatewayServers'] })
      if (agentSpecNotRewritten(r)) setNotApplied(true)
      else onClose()
    },
    onError: (err) => {
      if (err instanceof ApiError && err.status === 409) {
        setSubmitError(i18nT('components.mcpCustomServerModal.name_already_in_use_pick_a_different_server_name'))
      } else {
        setSubmitError(err instanceof Error ? err.message : String(err))
      }
    },
  })

  const updateMutation = useMutation({
    mutationFn: () => api.mcpCustomUpdate(editName!, parsed!.ok ? parsed!.servers[editName!] : {}),
    onSuccess: (r) => {
      queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
      queryClient.invalidateQueries({ queryKey: ['mcpGatewayServers'] })
      if (agentSpecNotRewritten(r)) setNotApplied(true)
      else onClose()
    },
    onError: (err) => setSubmitError(err instanceof Error ? err.message : String(err)),
  })

  const busy = addMutation.isPending || updateMutation.isPending
  const submit = () => {
    setSubmitError(null)
    if (!canSubmit || busy || notApplied) return
    if (editing) updateMutation.mutate()
    else addMutation.mutate()
  }

  // Typed spec JSON is lost on close, so Escape / a backdrop click must not
  // dismiss it. An untouched edit form (text still equals the loaded spec) and
  // an applied save both close freely.
  const dirty = !notApplied && (editing ? text !== loadedText : text.trim() !== '')

  return (
    <Modal
      open={open}
      onClose={onClose}
      guardAccidentalDismiss={dirty}
      title={editing
        ? i18nT('components.mcpCustomServerModal.edit_json', { name: editName })
        : i18nT('components.mcpCustomServerModal.add_custom_server')}
      maxWidth={640}
    >
      <div className="flex flex-col gap-3 p-1" {...maybe(editing ? undefined : 'mcp.custom-form', guideAnchor)}>
        {!editing && (
          <p className="text-xs text-muted m-0">
            <Trans
              i18nKey="components.mcpCustomServerModal.paste_config_hint"
              components={{
                servers: <code>{i18nT('components.mcpCustomServerModal.mcpservers')}</code>,
                map: <code>{'{name: spec}'}</code>,
                command: <code>{i18nT('components.mcpCustomServerModal.command')}</code>,
                args: <code>{i18nT('components.mcpCustomServerModal.args')}</code>,
                env: <code>{i18nT('components.mcpCustomServerModal.env')}</code>,
                url: <code>{i18nT('components.mcpCustomServerModal.url')}</code>,
                headers: <code>{i18nT('components.mcpCustomServerModal.headers')}</code>,
              }}
            />
          </p>
        )}
        {editing && specQuery.isLoading && (
          <span className="flex items-center gap-1.5 text-xs text-muted" role="status">
            <Loader2 size={13} className="animate-spin" aria-hidden="true" /> {i18nT('components.mcpCustomServerModal.loading_current_spec')}
          </span>
        )}
        {/* No hand-off: the spec JSON textarea below is unsaved. */}
        {editing && specQuery.isError && (
          <ErrorNotice
            variant="inline"
            className="text-xs"
            message={specQuery.error instanceof Error && specQuery.error.message ? specQuery.error.message : i18nT('components.mcpCustomServerModal.failed_to_load_spec')}
            testId="mcp-custom-spec-load-error"
          />
        )}
        {editing && !!specQuery.data && Object.keys(specQuery.data.spec.headers ?? {}).length > 0 && (
          <p className="text-xs text-text m-0" role="note">
            <Trans
              i18nKey="components.mcpCustomServerModal.stored_header_values_are_hidden"
              // The value the read put in place of every stored header value:
              // a save that sends it back unchanged keeps the stored value. It
              // is the chip's child, never a value, so <Trans> never parses it.
              components={{ marker: <code className="font-mono">{Object.values(specQuery.data.spec.headers ?? {})[0]}</code> }}
            />
          </p>
        )}

        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder={editing ? '' : PLACEHOLDER}
          spellCheck={false}
          aria-label={editing ? i18nT('components.mcpCustomServerModal.server_spec_json') : i18nT('components.mcpCustomServerModal.servers_json')}
          {...maybe(editing ? undefined : 'mcp.custom-json', guideAnchor)}
          className={`w-full ${editing ? 'min-h-[220px]' : 'min-h-[400px]'} rounded-md border border-border bg-bg px-3 py-2 font-mono text-[12px] text-text focus-ring-accent resize-y`}
        />

        {parsed && !parsed.ok && (
          <span className="flex items-center gap-1 text-xs text-warn" role="alert">
            <AlertTriangle size={13} aria-hidden="true" /> {parsed.error}
          </span>
        )}

        {waitingForName && (
          <p className="text-xs text-muted m-0">{i18nT('components.mcpCustomServerModal.that_looks_like_a_single_server_spec_give_it_a_n')}</p>
        )}
        {!editing && parsed?.ok && parsed.needsName && (
          <input
            value={bareName}
            onChange={(e) => setBareName(e.target.value)}
            placeholder={i18nT('components.mcpCustomServerModal.server_name')}
            aria-label={i18nT('components.mcpCustomServerModal.server_name_2')}
            className="w-60 rounded-md border border-border bg-bg px-3 py-1.5 font-mono text-[12px] text-text focus-ring-accent"
          />
        )}

        {!editing && canSubmit && (
          <div className="rounded-md border border-border bg-bg-elevated px-3 py-2">
            <div className="text-[11px] uppercase tracking-wide text-muted mb-1">{i18nT('components.mcpCustomServerModal.will_add')}</div>
            <ul className="m-0 p-0 list-none space-y-0.5">
              {previewNames.map((n) => (
                <li key={n} className="text-[12px] flex items-baseline gap-2 min-w-0">
                  <code className="font-semibold shrink-0">{n}</code>
                  <span className="text-muted font-mono truncate">{specSummary(parsed!.ok ? parsed!.servers[n] : {})}</span>
                </li>
              ))}
            </ul>
          </div>
        )}

        {/* No hand-off: the spec JSON textarea (and the bare-server name) is
            unsaved — the save that failed is exactly what it holds. The
            client-side parse hint above stays plain validation text. */}
        <ErrorNotice
          variant="inline"
          className="text-xs"
          message={submitError}
          report={submitError ? reportForError(editing ? updateMutation.error : addMutation.error) : undefined}
          testId="mcp-custom-submit-error"
        />
        {notApplied && <AgentSpecNotRewrittenNotice askAgent={askAgent} />}

        <div className="flex items-center justify-between gap-3 pt-1">
          {!editing ? (
            <label className="flex items-center gap-2 text-xs text-text cursor-pointer select-none">
              <input
                type="checkbox"
                checked={enableNow}
                // Named from the SAME key as the visible text beside it: the
                // wrapping label makes that text a click target, this names the
                // control, and the muted sentence after it is elaboration the
                // name deliberately leaves out.
                aria-label={i18nT('components.mcpCustomServerModal.enable_immediately')}
                onChange={(e) => setEnableNow(e.target.checked)}
                className="accent-[var(--accent)]"
              />
              {i18nT('components.mcpCustomServerModal.enable_immediately')}
              <span className="text-muted">{i18nT('components.mcpCustomServerModal.otherwise_added_disabled_enable_in_the_table')}</span>
            </label>
          ) : (
            <span className="text-xs text-muted">{i18nT('components.mcpCustomServerModal.saving_keeps_the_server_s_enabled_disabled_state')}</span>
          )}
          <div className="flex items-center gap-2 shrink-0">
            {/* After a save that landed, "Cancel" would read as discarding it. */}
            <Btn onClick={onClose}>
              {notApplied ? i18nT('app.close') : i18nT('components.mcpCustomServerModal.cancel')}
            </Btn>
            {/* Once the save landed, Close is the only action left. */}
            {!notApplied && (
            <Btn primary onClick={submit} disabled={!canSubmit || busy}>
              {busy ? (
                <Loader2 size={14} className="animate-spin" aria-hidden="true" />
              ) : (
                <Check size={14} aria-hidden="true" />
              )}
              {editing ? i18nT('components.mcpCustomServerModal.save') : `Add${previewNames.length > 1 ? ` ${previewNames.length} servers` : ''}`}
            </Btn>
            )}
          </div>
        </div>
      </div>
    </Modal>
  )
}
