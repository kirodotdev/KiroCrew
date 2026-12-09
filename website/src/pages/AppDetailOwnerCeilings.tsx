/**
 * The app detail page's settings only the owner changes: one card per ceiling file the app
 * declares (`ownerCeilings` in `app.json`), with a plain form control per declared field.
 * The app reads the file and cannot change it; its own page shows the values and links
 * here, to `/apps/detail/<name>#owner-ceilings` ({@link OWNER_CEILINGS_ANCHOR}).
 *
 * Owner only, the read too: `GET /api/apps/{name}/owner-ceilings` and
 * `PUT /api/apps/{name}/owner-ceilings/{file}` refuse every other caller, the app's own
 * token included, so a session the owner gate refuses sees nothing here. A file the
 * gateway cannot read, a damaged one, one holding values this form cannot show, and one
 * core does not serve for the app each show why, with no form: a save there would replace
 * what nobody could see.
 */
import { useEffect, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import type { AppOwnerCeiling, AppOwnerCeilings } from '../api/client/apps'
import { apiErrorCode, isPermissionRefusal } from '../api/apiError'
import { Btn, Card, CardTitle } from '../components/ui'
import ErrorNotice from '../components/ErrorNotice'
import { i18nT } from '../i18n/t'
import { reportForError, type ErrorReport } from '../utils/errorReport'
import { CeilingField, CeilingFormProblem, toForm, toWire, type CeilingFormValue } from './appDetailOwnerCeilingFields'

/** The fragment an app's page links to; the page scrolls here once the ceilings load. */
export const OWNER_CEILINGS_ANCHOR = 'owner-ceilings'

/** The label the app gave a declared key, for naming it to the owner. */
const labelOf = (c: AppOwnerCeiling, key: string | undefined) =>
  c.fields.find(f => f.key === key)?.label ?? key ?? ''

/** Why a ceiling shows no form, and where the owner fixes it (nothing in the product can). */
const STATE_TEXT: Record<string, (c: AppOwnerCeiling) => string> = {
  unreadable: c => i18nT('pages.appDetailPage.owner_ceilings_state_unreadable', { file: c.file, path: c.path ?? c.file }),
  corrupt: c => i18nT('pages.appDetailPage.owner_ceilings_state_corrupt', { file: c.file, path: c.path ?? c.file }),
  outside_shape: c => i18nT('pages.appDetailPage.owner_ceilings_state_outside_shape', { file: c.file, path: c.path ?? c.file, field: labelOf(c, c.errorField) }),
  refused: () => i18nT('pages.appDetailPage.owner_ceilings_state_refused'),
}

/** The stored values the form would send, or the problem that stops it from sending. */
function wireOf(ceiling: AppOwnerCeiling, draft: Record<string, CeilingFormValue>): { values: Record<string, unknown>; problem: string } {
  const values: Record<string, unknown> = {}
  try {
    for (const f of ceiling.fields) {
      const value = toWire(f, draft[f.key])
      if (value !== undefined) values[f.key] = value
    }
  } catch (e) {
    if (!(e instanceof CeilingFormProblem)) throw e
    return { values: {}, problem: e.message }
  }
  return { values, problem: '' }
}

function formOf(ceiling: AppOwnerCeiling): Record<string, CeilingFormValue> {
  const values = ceiling.values ?? {}
  return Object.fromEntries(ceiling.fields.map(f => [f.key, toForm(f, values[f.key])]))
}

function OwnerCeilingCard({ appName, ceiling, onSaved, onStale }: {
  appName: string
  ceiling: AppOwnerCeiling
  onSaved: (next: AppOwnerCeiling) => void
  onStale: () => void
}) {
  const [draft, setDraft] = useState(() => formOf(ceiling))
  const [dirty, setDirty] = useState(false)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState('')
  const [errorReport, setErrorReport] = useState<ErrorReport>()
  // A new revision or declaration (a save here, the page reading a change made elsewhere,
  // an app update) replaces the form in this same render, so no control ever renders
  // against a draft made for other fields.
  const [shownFor, setShownFor] = useState(ceiling)
  if (shownFor !== ceiling) {
    setShownFor(ceiling)
    setDraft(formOf(ceiling))
    setDirty(false)
  }
  const editable = ceiling.state === 'ok' || ceiling.state === 'absent'
  // Worked out as the owner types: while the form cannot be sent as entered (a repeated
  // name, a value with no name), Save is off and the hint beside it says why.
  const { values, problem } = wireOf(ceiling, draft)
  const save = async () => {
    if (problem) return
    setSaved(false)
    setError('')
    setErrorReport(undefined)
    setSaving(true)
    try {
      onSaved(await api.setAppOwnerCeiling(appName, ceiling.file, values, ceiling.revision))
      setSaved(true)
    } catch (e) {
      setErrorReport(reportForError(e))
      if (apiErrorCode(e) === 'owner_ceiling_changed') {
        setError(i18nT('pages.appDetailPage.owner_ceilings_changed'))
        onStale()
      } else {
        setError(i18nT('pages.appDetailPage.owner_ceilings_save_failed', { error: e instanceof Error ? e.message : String(e) }))
      }
    } finally {
      setSaving(false)
    }
  }
  return (
    // `!overflow-clip`: the card's own `overflow: hidden` would make it the Save row's
    // sticky scrollport, so the row would scroll away with the form instead of pinning.
    <Card data-testid="app-owner-ceiling" className="!overflow-clip">
      <CardTitle>{ceiling.title}</CardTitle>
      {ceiling.description && <div className="mt-1 text-[13px] text-text">{ceiling.description}</div>}
      <div className="mt-1 text-[12px] text-muted">{i18nT('pages.appDetailPage.owner_ceilings_hint')}</div>
      {!editable ? (
        // No form, so no draft to lose: the hand-off explains the failure. The text itself
        // says the file is fixed by hand, since no agent can reach it.
        <ErrorNotice
          message={STATE_TEXT[ceiling.state]?.(ceiling) ?? ceiling.state}
          variant="inline"
          askAgent
          askAgentLabel={i18nT('pages.appDetailPage.owner_ceilings_ask_why')}
          askAgentPrompt={i18nT('pages.appDetailPage.owner_ceilings_ask_why_prompt', { message: STATE_TEXT[ceiling.state]?.(ceiling) ?? ceiling.state })}
        />
      ) : (
        <>
          <div className="mt-3 grid gap-3">
            {ceiling.fields.map(f => (
              <CeilingField
                key={f.key}
                field={f}
                value={draft[f.key]}
                id={`owner-ceiling-${appName}-${ceiling.file}-${f.key}`}
                disabled={saving}
                onChange={next => { setDraft(d => ({ ...d, [f.key]: next })); setDirty(true); setSaved(false) }}
              />
            ))}
          </div>
          {/* Sticky, so Save and what it last said stay in view at the bottom of a long form.
              `!sticky` because the card positions each of its children `relative`. */}
          <div className="!sticky bottom-0 z-10 mt-3 grid gap-2 border-t border-border bg-card py-2" data-testid="owner-ceiling-save-row">
            {/* No hand-off: the unsaved form is local state that the hand-off's navigation would discard. */}
            {error && <ErrorNotice message={error} report={errorReport} variant="inline" />}
            <div className="flex items-center gap-2">
              <Btn primary onClick={() => void save()} disabled={saving || !dirty || Boolean(problem)} busy={saving}>{i18nT('pages.appDetailPage.owner_ceilings_save')}</Btn>
              {problem && (
                <span className="text-[12px] text-warn" data-testid="owner-ceiling-hint">
                  {i18nT('pages.appDetailPage.owner_ceilings_save_failed', { error: problem })}
                </span>
              )}
              {saved && <span className="text-[12px] text-ok-text" role="status">{i18nT('pages.appDetailPage.owner_ceilings_saved')}</span>}
            </div>
          </div>
        </>
      )}
    </Card>
  )
}

export default function AppDetailOwnerCeilings({ appName, declared }: { appName: string; declared: unknown }) {
  const enabled = Array.isArray(declared) && declared.length > 0
  const queryClient = useQueryClient()
  const key = ['apps', appName, 'owner-ceilings']
  const query = useQuery<AppOwnerCeilings>({ queryKey: key, queryFn: () => api.getAppOwnerCeilings(appName), enabled })
  const { hash } = useLocation()
  const anchor = useRef<HTMLDivElement>(null)
  const loaded = Boolean(query.data)
  useEffect(() => {
    if (loaded && hash === `#${OWNER_CEILINGS_ANCHOR}`) anchor.current?.scrollIntoView?.({ block: 'start' })
  }, [loaded, hash])
  if (!enabled) return null
  if (query.isError) {
    // A session the owner gate refuses is not a failure to show: these are the owner's.
    if (isPermissionRefusal(query.error)) return null
    const message = query.error instanceof Error ? query.error.message : String(query.error)
    return (
      <Card data-testid="app-owner-ceilings-error">
        <CardTitle>{i18nT('pages.appDetailPage.owner_ceilings_title')}</CardTitle>
        <ErrorNotice message={message} variant="inline" askAgent />
      </Card>
    )
  }
  const ceilings = query.data?.ceilings ?? []
  if (ceilings.length === 0) return null
  const replace = (next: AppOwnerCeiling) =>
    queryClient.setQueryData<AppOwnerCeilings>(key, old => ({ ceilings: (old?.ceilings ?? []).map(c => (c.file === next.file ? next : c)) }))
  return (
    <div id={OWNER_CEILINGS_ANCHOR} ref={anchor} className="grid gap-3 scroll-mt-4" data-testid="app-owner-ceilings">
      {ceilings.map(c => (
        <OwnerCeilingCard key={c.file} appName={appName} ceiling={c} onSaved={replace} onStale={() => void query.refetch()} />
      ))}
    </div>
  )
}
