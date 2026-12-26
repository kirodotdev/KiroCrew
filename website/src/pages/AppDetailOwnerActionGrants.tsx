/**
 * The app detail page's "Allowed without asking" card: the owner's standing grants for this
 * app's owner actions, each with what it covers, when it ends and how many uses are left,
 * and a Revoke button. A grant is made only by the owner's press on its card in a chat,
 * so this card lists and ends them; it makes none. A successful empty list hides the card.
 *
 * Owner only: `GET /api/owner-actions/grants` and its revoke refuse any other caller.
 */
import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import type { OwnerActionGrant } from '../api/client/apps'
import { Btn, Card, CardTitle } from '../components/ui'
import ErrorNotice from '../components/ErrorNotice'
import { fmtDateNumeric, fmtNumber } from '../i18n/format'
import { i18nT } from '../i18n/t'
import { useHeldReadError } from '../utils/queryReadFailed'
import { errMessage } from '../utils/thunkError'

function covered(grant: OwnerActionGrant): string {
  const scope = grant.scope ?? {}
  const line = coveredLine(grant)
  return scope.for_app ? i18nT('pages.appDetailPage.owner_grant_for_app', { what: line, app: scope.for_app }) : line
}

function coveredLine(grant: OwnerActionGrant): string {
  const scope = grant.scope ?? {}
  if (grant.kind === 'host.attach') return i18nT('pages.appDetailPage.owner_grant_attach', { glob: scope.destination ?? '' })
  if (grant.kind === 'host.detach') {
    return scope.clean
      ? i18nT('pages.appDetailPage.owner_grant_detach_clean', { glob: scope.destination ?? '' })
      : i18nT('pages.appDetailPage.owner_grant_detach', { glob: scope.destination ?? '' })
  }
  if (grant.kind === 'pod_sign_in.set_mode') return i18nT('pages.appDetailPage.owner_grant_mode', { modes: (scope.modes ?? []).join(', ') })
  return grant.kind
}

/** The app's standing owner action grants. A grant can stand for an app that declares no
 * `ownerActions` (a cross-app attach), so every app's are read; a failed read is shown only
 * for an app that declares them. */
export default function AppDetailOwnerActionGrants({ appName, declared = true }: { appName: string; declared?: boolean }) {
  const qc = useQueryClient()
  const key = ['owner-action-grants', appName]
  const grants = useQuery({ queryKey: key, queryFn: () => api.getOwnerActionGrants(appName) })
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const rows = grants.data?.grants ?? []
  const read = useHeldReadError(grants)
  if (rows.length === 0 && (!read.failed || !declared)) return null
  const revoke = async (id: string) => {
    setBusy(id)
    setError('')
    try {
      await api.revokeOwnerActionGrant(id)
      await qc.invalidateQueries({ queryKey: key })
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy('')
    }
  }
  return (
    <Card data-testid="owner-action-grants">
      <CardTitle>{i18nT('pages.appDetailPage.owner_grants_title')}</CardTitle>
      {read.failed && <ErrorNotice variant="inline" askAgent
        impact={rows.length ? 'partial' : 'blocking'}
        title={i18nT('pages.appDetailPage.owner_grants_failed')}
        message={errMessage(read.error) || i18nT('components.appHost.failed_to_load')} />}
      <ul className="flex flex-col gap-2 text-[13px]">
        {rows.map(g => (
          <li key={g.id} className="flex flex-wrap items-center gap-2">
            <span className="flex-1 min-w-0">{covered(g)}</span>
            <span className="text-muted">
              {i18nT('pages.appDetailPage.owner_grant_ends', { date: fmtDateNumeric(new Date(g.expires_at * 1000)) })}
              {g.uses_left != null && <> · {i18nT('pages.appDetailPage.owner_grant_uses', { n: fmtNumber(g.uses_left) })}</>}
            </span>
            <Btn disabled={busy === g.id} onClick={() => revoke(g.id)}>
              {i18nT('pages.appDetailPage.owner_grant_revoke')}
            </Btn>
          </li>
        ))}
      </ul>
      {/* The grant is still live after a failed Revoke: hand the error to the agent. */}
      {error && <ErrorNotice variant="inline" askAgent
        title={i18nT('pages.appDetailPage.owner_grant_revoke_failed')} message={error} />}
    </Card>
  )
}
