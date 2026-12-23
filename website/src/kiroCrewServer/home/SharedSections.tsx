/**
 * Shared sessions and shared folders: what the person owns or is shared
 * (`GET /api/v1/folders`), split by `kind`. A session is one chat shared on its
 * own; a folder holds many. Each row has its owner, pool and whether its runner
 * is running, kept, saved or stopped. A kind with nothing in it is not drawn,
 * and with neither the page says so once. A server without shared folders
 * answers 404, and nothing is drawn.
 */
import type { UseQueryResult } from '@tanstack/react-query'
import { FolderOpen, MessageSquare } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import { i18nT } from '../../i18n/t'
import { errorText } from '../queries'
import { leaseStateLabel } from '../pools/poolModel'
import type { SharedFolder } from '../types'
import { EmptyLine, RowCard, RowIcon, SectionTitle } from './parts'

export function SharedIcon({ kind }: { kind: SharedFolder['kind'] }) {
  return kind === 'session'
    ? <MessageSquare size={16} aria-hidden="true" data-testid="shared-session-icon" />
    : <FolderOpen size={16} aria-hidden="true" data-testid="shared-folder-icon" />
}

function runnerState(shared: SharedFolder): string {
  if (!shared.lease_state || shared.lease_state === 'ended' || shared.lease_state === 'failed') {
    return i18nT(shared.kind === 'session' ? 'kiroCrewServer.home.session_stopped' : 'kiroCrewServer.home.folder_stopped')
  }
  return leaseStateLabel(shared.lease_state)
}

function SharedRow({ shared }: { shared: SharedFolder }) {
  const yours = shared.kind === 'session' ? 'kiroCrewServer.home.session_yours' : 'kiroCrewServer.home.folder_yours'
  const owner = shared.mine ? i18nT(yours) : shared.owner.name || shared.owner.email || ''
  const line = [owner, shared.pool_name, runnerState(shared)].filter(Boolean).join(' · ')
  return (
    <div className="flex items-center gap-3" data-testid={`${shared.kind}-row`}>
      <RowIcon live={shared.lease_state === 'active'}><SharedIcon kind={shared.kind} /></RowIcon>
      <div className="min-w-0 flex-1">
        <div className="truncate text-[13px] font-semibold text-text-strong" title={shared.name}>{shared.name}</div>
        <div className="truncate text-[12px] text-muted">{line}</div>
      </div>
    </div>
  )
}

function SharedSection({ testId, label, rows }: { testId: string; label: string; rows: SharedFolder[] }) {
  if (rows.length === 0) return null
  return (
    <section data-testid={testId}>
      <SectionTitle label={label} count={rows.length} />
      <RowCard>{rows.map(s => <SharedRow key={s.id} shared={s} />)}</RowCard>
    </section>
  )
}

export function SharedSections({ shared }: { shared: UseQueryResult<SharedFolder[] | null> }) {
  if (shared.isPending || shared.data === null) return null
  const rows = shared.data ?? []
  if (shared.isError || rows.length === 0) {
    return (
      <section data-testid="home-shared">
        <SectionTitle label={i18nT('kiroCrewServer.home.shared')} />
        {shared.isError
          ? <ErrorNotice message={errorText(shared.error, i18nT('kiroCrewServer.home.shared_failed'))} noHandoffReason="the portal runs no agent" />
          : <EmptyLine testId="nothing-shared">{i18nT('kiroCrewServer.home.shared_none')}</EmptyLine>}
      </section>
    )
  }
  return (
    <>
      <SharedSection testId="home-sessions" label={i18nT('kiroCrewServer.home.sessions')} rows={rows.filter(s => s.kind === 'session')} />
      <SharedSection testId="home-folders" label={i18nT('kiroCrewServer.home.folders')} rows={rows.filter(s => s.kind === 'folder')} />
    </>
  )
}
