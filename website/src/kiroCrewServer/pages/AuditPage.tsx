/**
 * Audit log (administrators only): every sign-in, Crew change, share and
 * settings change the server recorded, newest first, a page at a time, read
 * as sentences: who did what, to which Crew or person, by name. The raw
 * action and ids stay one hover away for whoever needs to match them.
 */
import { useState } from 'react'
import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { motion } from 'framer-motion'
import { Download } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import SimpleSelect from '../../components/SimpleSelect'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { QK, errorText, useServerInfo } from '../queries'
import { ago, when } from '../time'
import type { AuditEntry, ProviderInfo } from '../types'
import { downloadBlob } from '../../utils/download'
import { auditCsv, detailPhrases, groupRuns, type AuditGroup } from './auditDetail'
import { ART, CardSkeletons, PortalEmpty, PortalPageHeader } from '../art'

const PAGE = 50

/** Every action the server writes to the log, and the catalog sentence it
 *  reads as (test_kirocrew_server_audit_labels.py pins these against the
 *  server's audit calls). Any other action shows as recorded. */
export const ACTION_KEYS: Readonly<Record<string, string>> = {
  'account.create': 'kiroCrewServer.auditAction.account_create',
  'account.reset': 'kiroCrewServer.auditAction.account_reset',
  'auth.password_changed': 'kiroCrewServer.auditAction.auth_password_changed',
  'auth.password_set': 'kiroCrewServer.auditAction.auth_password_set',
  'auth.refused': 'kiroCrewServer.auditAction.auth_refused',
  'auth.sign_in': 'kiroCrewServer.auditAction.auth_sign_in',
  'auth.sign_out': 'kiroCrewServer.auditAction.auth_sign_out',
  'connect.approve': 'kiroCrewServer.auditAction.connect_approve',
  'connect.deny': 'kiroCrewServer.auditAction.connect_deny',
  'connect.refused': 'kiroCrewServer.auditAction.connect_refused',
  'folder.create': 'kiroCrewServer.auditAction.folder_create',
  'folder.rename': 'kiroCrewServer.auditAction.folder_rename',
  'folder.delete': 'kiroCrewServer.auditAction.folder_delete',
  'folder.share': 'kiroCrewServer.auditAction.folder_share',
  'folder.unshare': 'kiroCrewServer.auditAction.folder_unshare',
  'folder.lease': 'kiroCrewServer.auditAction.folder_lease',
  'folder.session_start': 'kiroCrewServer.auditAction.folder_session_start',
  'folder.turn': 'kiroCrewServer.auditAction.folder_turn',
  'harness_sign_in.remove': 'kiroCrewServer.auditAction.harness_sign_in_remove',
  'harness_sign_in.set': 'kiroCrewServer.auditAction.harness_sign_in_set',
  'lease.end': 'kiroCrewServer.auditAction.lease_end',
  'lease.exec': 'kiroCrewServer.auditAction.lease_exec',
  'lease.failed': 'kiroCrewServer.auditAction.lease_failed',
  'lease.fork': 'kiroCrewServer.auditAction.lease_fork',
  'lease.hold': 'kiroCrewServer.auditAction.lease_hold',
  'lease.hold_set': 'kiroCrewServer.auditAction.lease_hold_set',
  'lease.placed': 'kiroCrewServer.auditAction.lease_placed',
  'lease.request': 'kiroCrewServer.auditAction.lease_request',
  'lease.resume': 'kiroCrewServer.auditAction.lease_resume',
  'lease.stop': 'kiroCrewServer.auditAction.lease_stop',
  'lease.suspend': 'kiroCrewServer.auditAction.lease_suspend',
  'lease.session_attach': 'kiroCrewServer.auditAction.lease_session_attach',
  'lease.upload': 'kiroCrewServer.auditAction.lease_upload',
  'member_group.create': 'kiroCrewServer.auditAction.member_group_create',
  'member_group.delete': 'kiroCrewServer.auditAction.member_group_delete',
  'member_group.update': 'kiroCrewServer.auditAction.member_group_update',
  'member.role': 'kiroCrewServer.auditAction.member_role',
  'member.secrets_deleted': 'kiroCrewServer.auditAction.member_secrets_deleted',
  'member.status': 'kiroCrewServer.auditAction.member_status',
  'metrics_token.create': 'kiroCrewServer.auditAction.metrics_token_create',
  'metrics_token.revoke': 'kiroCrewServer.auditAction.metrics_token_revoke',
  'compute_group.create': 'kiroCrewServer.auditAction.compute_group_create',
  'compute_group.delete': 'kiroCrewServer.auditAction.compute_group_delete',
  'compute_group.update': 'kiroCrewServer.auditAction.compute_group_update',
  'pool.cloud_remove': 'kiroCrewServer.auditAction.pool_cloud_remove',
  'pool.cloud_sandbox_fork': 'kiroCrewServer.auditAction.pool_cloud_sandbox_fork',
  'pool.cloud_sandbox_start': 'kiroCrewServer.auditAction.pool_cloud_sandbox_start',
  'pool.cloud_sandbox_stop': 'kiroCrewServer.auditAction.pool_cloud_sandbox_stop',
  'pool.cloud_set': 'kiroCrewServer.auditAction.pool_cloud_set',
  'pool.create': 'kiroCrewServer.auditAction.pool_create',
  'pool.delete': 'kiroCrewServer.auditAction.pool_delete',
  'pool.token_create': 'kiroCrewServer.auditAction.pool_token_create',
  'pool.token_revoke': 'kiroCrewServer.auditAction.pool_token_revoke',
  'pool.update': 'kiroCrewServer.auditAction.pool_update',
  'runner.cloud_revoke': 'kiroCrewServer.auditAction.runner_cloud_revoke',
  'runner.delete': 'kiroCrewServer.auditAction.runner_delete',
  'runner.desktop_register': 'kiroCrewServer.auditAction.runner_desktop_register',
  'runner.desktop_remove': 'kiroCrewServer.auditAction.runner_desktop_remove',
  'runner.drain': 'kiroCrewServer.auditAction.runner_drain',
  'runner.retire': 'kiroCrewServer.auditAction.runner_retire',
  'runner.retired': 'kiroCrewServer.auditAction.runner_retired',
  'runner.enroll': 'kiroCrewServer.auditAction.runner_enroll',
  'runner.register': 'kiroCrewServer.auditAction.runner_register',
  'runner.register_refused': 'kiroCrewServer.auditAction.runner_register_refused',
  'runner.registration_token': 'kiroCrewServer.auditAction.runner_registration_token',
  'runner.rotate': 'kiroCrewServer.auditAction.runner_rotate',
  'runner.undrain': 'kiroCrewServer.auditAction.runner_undrain',
  'runner.update': 'kiroCrewServer.auditAction.runner_update',
  'runner.work_lost': 'kiroCrewServer.auditAction.runner_work_lost',
  'secret.create': 'kiroCrewServer.auditAction.secret_create',
  'secret.delete': 'kiroCrewServer.auditAction.secret_delete',
  'secret.mount': 'kiroCrewServer.auditAction.secret_mount',
  'secret.update': 'kiroCrewServer.auditAction.secret_update',
  'shared_session.create': 'kiroCrewServer.auditAction.shared_session_create',
  'shared_session.rename': 'kiroCrewServer.auditAction.shared_session_rename',
  'shared_session.delete': 'kiroCrewServer.auditAction.shared_session_delete',
  'shared_session.share': 'kiroCrewServer.auditAction.shared_session_share',
  'shared_session.unshare': 'kiroCrewServer.auditAction.shared_session_unshare',
  'shared_session.lease': 'kiroCrewServer.auditAction.shared_session_lease',
  'shared_session.turn': 'kiroCrewServer.auditAction.shared_session_turn',
  'settings.revert': 'kiroCrewServer.auditAction.settings_revert',
  'settings.save': 'kiroCrewServer.auditAction.settings_save',
  'settings.test': 'kiroCrewServer.auditAction.settings_test',
  'setup.complete': 'kiroCrewServer.auditAction.setup_complete',
  'setup.refused': 'kiroCrewServer.auditAction.setup_refused',
  'token.create': 'kiroCrewServer.auditAction.token_create',
  'token.delete': 'kiroCrewServer.auditAction.token_delete',
}

/** The filter's categories: an action prefix the server matches. */
const CATEGORIES: { prefix: string; key: string }[] = [
  { prefix: '', key: 'kiroCrewServer.audit.cat_all' },
  { prefix: 'auth.', key: 'kiroCrewServer.audit.cat_auth' },
  { prefix: 'member.', key: 'kiroCrewServer.audit.cat_member' },
  { prefix: 'pool.', key: 'kiroCrewServer.audit.cat_pool' },
  { prefix: 'lease.', key: 'kiroCrewServer.audit.cat_lease' },
  { prefix: 'runner.', key: 'kiroCrewServer.audit.cat_runner' },
  { prefix: 'settings.', key: 'kiroCrewServer.audit.cat_settings' },
  { prefix: 'token.', key: 'kiroCrewServer.audit.cat_token' },
]

export function actionLabel(action: string): string {
  const key = ACTION_KEYS[action]
  return key ? i18nT(key) : action
}

type Tone = 'danger' | 'quiet' | 'accent'

function toneOf(action: string): Tone {
  if (action.endsWith('refused') || action.endsWith('failed') || action.endsWith('_lost') || action.includes('delete') || action.includes('remove')) return 'danger'
  if (action.startsWith('auth.')) return 'quiet'
  return 'accent'
}

const DOT: Record<Tone, string> = { danger: 'bg-danger', quiet: 'bg-muted', accent: 'bg-accent' }

/** The time windows the log can be cut to, in seconds back from now (0: all of it). */
const WINDOWS: { seconds: number; key: string }[] = [
  { seconds: 0, key: 'kiroCrewServer.audit.window_all' },
  { seconds: 86_400, key: 'kiroCrewServer.audit.window_day' },
  { seconds: 7 * 86_400, key: 'kiroCrewServer.audit.window_week' },
  { seconds: 30 * 86_400, key: 'kiroCrewServer.audit.window_month' },
]

/** The most rows one export reads, a page at a time. */
const EXPORT_MAX = 5000

function AuditRow({ group, labels, providers, index }: { group: AuditGroup; labels: Record<string, string>; providers: readonly ProviderInfo[]; index: number }) {
  const { entry, count } = group
  const detail = detailPhrases(entry, labels, providers)
  // A sign-in names its own actor as its target: said once.
  const target = entry.target && entry.target !== entry.actor ? labels[entry.target] ?? entry.target : ''
  const tone = toneOf(entry.action)
  return (
    <motion.div
      initial={{ opacity: 0, y: 4 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.2, delay: Math.min(index, 12) * 0.02 }}
      className="flex items-start gap-3"
      data-testid="audit-row"
    >
      <span aria-hidden="true" className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${DOT[tone]}`} />
      <div className="min-w-0 flex-1">
        <div className="text-[13px] text-text">
          <span className="font-semibold text-text-strong" title={entry.actor ?? undefined}>{entry.actor_label || entry.actor || i18nT('kiroCrewServer.audit.system')}</span>
          {' '}
          <span className={tone === 'danger' ? 'text-danger-ink' : ''} title={entry.action} data-testid="audit-action">{actionLabel(entry.action)}</span>
          {target && (
            <>
              {' · '}
              <span className="font-medium text-text-strong" title={entry.target ?? undefined}>{target}</span>
            </>
          )}
          {count > 1 && (
            <span className="ml-1.5 text-muted" data-testid="audit-repeat">{i18nT('kiroCrewServer.audit.repeated', { n: count })}</span>
          )}
        </div>
        {detail.length > 0 && (
          <div className="mt-0.5 text-[12px] text-muted" data-testid="audit-detail">{detail.join(' · ')}</div>
        )}
      </div>
      <div className="shrink-0 text-right text-[12px] text-muted" title={count > 1 ? `${when(group.oldest)} – ${when(entry.at)}` : when(entry.at)}>{ago(entry.at)}</div>
    </motion.div>
  )
}

export function AuditPage() {
  const [actor, setActor] = useState('')
  const [category, setCategory] = useState('')
  const [span, setSpan] = useState(0)
  const [exporting, setExporting] = useState(false)
  const [exportError, setExportError] = useState('')
  // The window's start, fixed when it is picked, so the query key holds still.
  const [since, setSince] = useState(0)
  const members = useQuery({ queryKey: QK.members, queryFn: portalApi.listMembers, staleTime: 60_000 })
  const audit = useInfiniteQuery({
    queryKey: QK.audit(actor, category, since),
    queryFn: ({ pageParam }) => portalApi.audit(pageParam, PAGE, { actor, action: category, since }),
    initialPageParam: null as string | null,
    getNextPageParam: last => last.nextCursor ?? undefined,
  })
  const entries = audit.data?.pages.flatMap(p => p.entries) ?? []
  const labels = Object.assign({}, ...(audit.data?.pages.map(p => p.labels) ?? [])) as Record<string, string>
  const people = members.data ?? []
  const providers = useServerInfo().data?.providers ?? []
  const filtered = actor !== '' || category !== '' || span !== 0
  const groups = groupRuns(entries, labels, providers)
  const pickWindow = (value: string) => {
    const seconds = Number(value)
    setSpan(seconds)
    setSince(seconds ? Math.floor(Date.now() / 1000) - seconds : 0)
  }
  const exportCsv = async () => {
    setExporting(true)
    setExportError('')
    try {
      const rows: AuditEntry[] = []
      const names: Record<string, string> = {}
      let cursor: string | null = null
      do {
        const page = await portalApi.audit(cursor, 500, { actor, action: category, since })
        rows.push(...page.entries)
        Object.assign(names, page.labels)
        cursor = page.nextCursor
      } while (cursor !== null && rows.length < EXPORT_MAX)
      const stamp = new Date().toISOString().slice(0, 10)
      downloadBlob(new Blob([auditCsv(rows, names, actionLabel, providers)], { type: 'text/csv;charset=utf-8' }), `audit-log-${stamp}.csv`)
    } catch (err) {
      setExportError(errorText(err, i18nT('kiroCrewServer.audit.export_failed')))
    } finally {
      setExporting(false)
    }
  }

  return (
    <div className="min-h-0 flex-1 overflow-y-auto pb-8" data-testid="audit-page">
      <PortalPageHeader art={ART.audit} title={i18nT('kiroCrewServer.audit.title')} subtitle={i18nT('kiroCrewServer.audit.subtitle')} />
      <div className="px-4 md:px-6">
        <div className="mb-4 flex flex-wrap items-center gap-2" data-testid="audit-filters">
          <div className="min-w-0 flex-1 sm:max-w-[240px]">
            <SimpleSelect
              aria-label={i18nT('kiroCrewServer.audit.filter_actor')}
              options={['', ...people.map(m => m.id)]}
              optionLabels={[i18nT('kiroCrewServer.audit.anyone'), ...people.map(m => m.name || m.email)]}
              value={actor}
              onChange={setActor}
            />
          </div>
          <div className="min-w-0 flex-1 sm:max-w-[200px]">
            <SimpleSelect
              aria-label={i18nT('kiroCrewServer.audit.filter_category')}
              options={CATEGORIES.map(c => c.prefix)}
              optionLabels={CATEGORIES.map(c => i18nT(c.key))}
              value={category}
              onChange={setCategory}
            />
          </div>
          <div className="min-w-0 flex-1 sm:max-w-[200px]">
            <SimpleSelect
              aria-label={i18nT('kiroCrewServer.audit.filter_window')}
              options={WINDOWS.map(w => String(w.seconds))}
              optionLabels={WINDOWS.map(w => i18nT(w.key))}
              value={String(span)}
              onChange={pickWindow}
            />
          </div>
          <Btn className="sm:ml-auto" busy={exporting} disabled={exporting || entries.length === 0} onClick={() => { void exportCsv() }} data-testid="audit-export">
            <Download className="lucide-inline" aria-hidden="true" />
            {i18nT('kiroCrewServer.audit.export')}
          </Btn>
        </div>
        <ErrorNotice message={exportError || null} onDismiss={() => setExportError('')} className="mb-3" noHandoffReason="the portal runs no agent" />
        {audit.isPending ? <CardSkeletons count={4} /> : audit.isError && entries.length === 0 ? (
          <ErrorNotice message={errorText(audit.error, i18nT('kiroCrewServer.audit.load_failed'))} noHandoffReason="the portal runs no agent" />
        ) : entries.length === 0 ? (
          <PortalEmpty
            art={ART.audit}
            title={filtered ? i18nT('kiroCrewServer.audit.empty_filtered') : i18nT('kiroCrewServer.audit.empty')}
            action={filtered ? <Btn onClick={() => { setActor(''); setCategory(''); pickWindow('0') }}>{i18nT('kiroCrewServer.audit.clear_filters')}</Btn> : undefined}
          />
        ) : (
          <>
            <div data-settings-box="" className="overflow-hidden rounded-xl border border-border bg-card [&>*]:px-4 [&>*]:py-2.5 [&>*:not(:first-child)]:border-t [&>*:not(:first-child)]:border-border">
              {groups.map((g, i) => <AuditRow key={g.entry.id} group={g} labels={labels} providers={providers} index={i} />)}
            </div>
            {audit.isFetchNextPageError && <ErrorNotice message={errorText(audit.error, i18nT('kiroCrewServer.audit.load_failed'))} className="mt-3" noHandoffReason="the portal runs no agent" />}
            {audit.hasNextPage && (
              <div className="mt-3 flex justify-center">
                <Btn busy={audit.isFetchingNextPage} onClick={() => { void audit.fetchNextPage() }} data-testid="audit-more">{i18nT('kiroCrewServer.audit.more')}</Btn>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  )
}
