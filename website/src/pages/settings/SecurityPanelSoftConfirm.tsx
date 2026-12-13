/**
 * Settings -> Security -> Irreversible cloud commands (soft confirm).
 *
 * Kiro Crew asks before it runs a cloud CLI command that cannot be undone
 * (`security.soft_confirm`). The card's Always allow turns that row off for good;
 * this section lists the rows the owner turned off first (their own list, each
 * with a switch to ask again), then every row by CLI, searchable. Turn all off
 * sets one flag after a confirm step (every row runs with no card; each switch
 * stays editable to turn one back on), and Turn all on clears it. Separate from
 * Denied commands: a row here never refuses, it asks once.
 *
 * Reads and writes the owner-gated `/api/security/soft-confirm`.
 */
import { useMemo, useState } from 'react'
import { AlertTriangle } from 'lucide-react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { retryPolicy } from '../../api/queryClient'
import { Btn, Input, PanelSectionHeader, Toggle } from '../../components/ui'
import Modal from '../../components/Modal'
import { SettingsCard, SettingsSection } from '../../components/settings'
import { api, type SoftConfirmData, type SoftConfirmRow } from '../../api/client'
import { i18nT } from '../../i18n/t'
import ErrorNotice from '../../components/ErrorNotice'
import { isOwnerGateRefusal } from './SecurityPanelRedaction'

const QUERY_KEY = ['soft-confirm']
/** Verbs shown inline per row; the rest are counted. */
const VERBS_SHOWN = 3

/** One row: the command words (stored text, no translator), its reason, its switch. */
function SoftRow({ row, busy, onToggle }: { row: SoftConfirmRow; busy: boolean; onToggle: (next: boolean) => void }) {
  const more = row.verbs.length - VERBS_SHOWN
  return (
    <div className="flex items-start justify-between gap-3 py-2" data-testid="soft-confirm-row">
      <div className="min-w-0">
        <div className="font-mono text-[13px] text-text break-words">
          {row.command} {row.verbs.slice(0, VERBS_SHOWN).join(', ')}
          {more > 0 && <span className="text-muted"> {i18nT('pages.settings.securityPanel.softConfirm.more_verbs', { number: more })}</span>}
        </div>
        <div className="text-[11px] text-muted break-words">{row.why}</div>
      </div>
      <span className="shrink-0 flex items-center gap-2">
        <label htmlFor={`soft-confirm-${row.id}`} className="text-[12px] text-muted cursor-pointer">{i18nT('pages.settings.securityPanel.softConfirm.switch_label')}</label>
        <Toggle id={`soft-confirm-${row.id}`} checked={row.enabled} disabled={busy} onChange={onToggle} label={row.command} />
      </span>
    </div>
  )
}

function SoftConfirmCard() {
  const qc = useQueryClient()
  const [filter, setFilter] = useState('')
  const [confirmAllOff, setConfirmAllOff] = useState(false)
  const { data, isError, error } = useQuery<SoftConfirmData>({
    queryKey: QUERY_KEY,
    queryFn: api.softConfirm,
    staleTime: 0,
    // A non-owner's refusal is a fact about the viewer; a retry writes another audited refusal.
    retry: (count, err) => !isOwnerGateRefusal(err) && retryPolicy(count, err),
  })
  const toggle = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) => api.setSoftConfirmRow(id, enabled),
    onSuccess: next => qc.setQueryData(QUERY_KEY, next),
  })
  const all = useMutation({
    mutationFn: (enabled: boolean) => api.setSoftConfirmAll(enabled),
    onSuccess: next => qc.setQueryData(QUERY_KEY, next),
  })
  const busy = toggle.isPending || all.isPending
  const allOff = !isError && !!data?.all_off
  const rows = useMemo(() => (isError ? [] : data?.rows ?? []), [data, isError])
  const off = rows.filter(row => !row.enabled)
  const needle = filter.trim().toLowerCase()
  const shown = needle
    ? rows.filter(row => `${row.command} ${row.verbs.join(' ')}`.toLowerCase().includes(needle))
    : rows
  const byCli = new Map<string, SoftConfirmRow[]>()
  for (const row of shown) byCli.set(row.cli, [...(byCli.get(row.cli) ?? []), row])
  const onToggle = (row: SoftConfirmRow) => (enabled: boolean) => toggle.mutate({ id: row.id, enabled })

  return (
    <SettingsCard>
      {isError && (
        <ErrorNotice
          variant="inline"
          askAgent
          message={i18nT(isOwnerGateRefusal(error)
            ? 'pages.settings.securityPanel.softConfirm.owner_only'
            : 'pages.settings.securityPanel.softConfirm.load_failed')}
          testId="soft-confirm-read-failed"
        />
      )}
      <ErrorNotice
        variant="inline"
        askAgent
        message={toggle.isError || all.isError ? i18nT('pages.settings.securityPanel.softConfirm.write_failed') : null}
        onDismiss={() => { toggle.reset(); all.reset() }}
      />
      {data && !isError && (
        <div className="flex flex-col gap-4">
          <div className="flex justify-end">
            {allOff
              ? <Btn disabled={busy} onClick={() => all.mutate(true)}>{i18nT('pages.settings.securityPanel.softConfirm.turn_all_on')}</Btn>
              : <Btn danger disabled={busy} onClick={() => setConfirmAllOff(true)}>{i18nT('pages.settings.securityPanel.softConfirm.turn_all_off')}</Btn>}
          </div>
          <div>
            <PanelSectionHeader className="mb-1" label={i18nT('pages.settings.securityPanel.softConfirm.off_title')} count={off.length} />
            {/* Under Turn all off every row is in this list; a line says so instead of listing them all. */}
            {allOff
              ? <p className="text-[12px] text-warn" data-testid="soft-confirm-all-off">{i18nT('pages.settings.securityPanel.softConfirm.all_off_notice')}</p>
              : off.length > 0 && (
                <div className="divide-y divide-border" data-testid="soft-confirm-off">
                  {off.map(row => <SoftRow key={row.id} row={row} busy={busy} onToggle={onToggle(row)} />)}
                </div>
              )}
          </div>
          <div>
            <PanelSectionHeader className="mb-1" label={i18nT('pages.settings.securityPanel.softConfirm.all_title')} count={rows.length} />
            <Input
              value={filter}
              onChange={e => setFilter(e.target.value)}
              placeholder={i18nT('pages.settings.securityPanel.softConfirm.search_placeholder')}
              aria-label={i18nT('pages.settings.securityPanel.softConfirm.search_placeholder')}
              className="mb-2"
            />
            {[...byCli.entries()].map(([cli, group]) => (
              <details key={cli} open={!!needle} className="border-t border-border first:border-t-0">
                <summary className="cursor-pointer select-none py-2 font-mono text-[13px] text-text">
                  {cli} <span className="text-muted">({group.length})</span>
                </summary>
                <div className="divide-y divide-border pl-3">
                  {group.map(row => <SoftRow key={row.id} row={row} busy={busy} onToggle={onToggle(row)} />)}
                </div>
              </details>
            ))}
          </div>
        </div>
      )}
      <Modal
        open={confirmAllOff}
        onClose={() => setConfirmAllOff(false)}
        guideTrustRoot
        title={i18nT('pages.settings.securityPanel.softConfirm.all_off_title')}
        maxWidth={480}
        footer={
          <>
            <Btn onClick={() => setConfirmAllOff(false)}>{i18nT('pages.settings.securityPanel.softConfirm.cancel')}</Btn>
            <Btn danger onClick={() => { setConfirmAllOff(false); all.mutate(false) }}>
              {i18nT('pages.settings.securityPanel.softConfirm.turn_all_off')}
            </Btn>
          </>
        }
      >
        <div className="flex items-start gap-3">
          <AlertTriangle size={18} className="text-warn shrink-0 mt-0.5" />
          <div className="text-[13px] text-text leading-relaxed">
            {i18nT('pages.settings.securityPanel.softConfirm.all_off_body', { number: rows.length })}
          </div>
        </div>
      </Modal>
    </SettingsCard>
  )
}

/** Settings -> Security -> Irreversible cloud commands. */
export function SoftConfirmSection() {
  return (
    <SettingsSection title={i18nT('pages.settings.securityPanel.softConfirm.section_title')} hint={i18nT('pages.settings.securityPanel.softConfirm.desc')}>
      <SoftConfirmCard />
    </SettingsSection>
  )
}
