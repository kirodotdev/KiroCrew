/**
 * The Crew log tab's Spend section: what this chat has cost since its first turn.
 *
 * Read from `GET /api/usage/chat-spend`, the per-turn usage rows the Telemetry
 * page's Spend tab reads, filtered to this chat and with no window. Those rows are
 * keyed by the chat, not by the crew log it writes now, so these totals do not start
 * over after a reset, a model switch or a compaction that restarts the chat, which
 * the Usage section above them does.
 *
 * Refreshed by the tab on the same turn edges as the crew-log folds
 * (`chatSpendKey`), never on a timer, except while the sub-agent part is still being
 * read for the first time.
 */
import { useQuery } from '@tanstack/react-query'
import { api } from '../../api/client'
import type { ChatSpend, ChatSpendRow } from '../../api/client/telemetry'
import ErrorNotice from '../../components/ErrorNotice'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { formatCost } from '../../utils/formatCost'
import { purposeLabel } from '../spendPurposeLabel'
import { Row, Section, Stat } from './crewLogAtoms'

/** The query key the tab invalidates when a turn ends. */
export const chatSpendKey = (slot: string) => ['chatSpend', slot] as const

/** How often the section asks again while the sub-agent part is still being read. */
export const SUBAGENTS_PENDING_POLL_MS = 1000

/** An amount in the chat's unit: dollars as money, credits to the Spend tab's decimal. */
const fmtAmount = (v: number, unit: ChatSpend['unit']): string =>
  unit === 'usd' ? formatCost(v) : fmtNumber(v, { maximumFractionDigits: 1 })

const amountLabel = (unit: ChatSpend['unit']): string =>
  unit === 'usd' ? i18nT('pages.telemetryPanel.cost_col') : i18nT('pages.telemetryPanel.credits_col')

/** One split of the total, every row of it. Drawn only when it has more than one row:
 *  with one, each cell repeats a figure the tiles above already carry (the Usage
 *  section's rule). A chat billed in both units gets a dollar column beside credits. */
function SplitTable({
  testId, nameCol, rows, unit, mixed, label,
}: {
  testId: string
  nameCol: string
  rows: ChatSpendRow[]
  unit: ChatSpend['unit']
  mixed: boolean
  label: (name: string) => string
}) {
  if (rows.length < 2) return null
  const th = 'font-normal text-muted text-[10.5px] py-[3px] border-b border-border'
  const td = 'py-[3px] border-b border-border'
  return (
    <table className="w-full border-collapse mt-2.5" data-testid={testId}>
      <thead>
        <tr>
          <th className={`text-left ${th}`}>{nameCol}</th>
          <th className={`text-right ${th}`}>{i18nT('pages.telemetryPanel.turns_col')}</th>
          <th className={`text-right ${th}`}>{amountLabel(unit)}</th>
          {mixed && <th className={`text-right ${th}`}>{i18nT('pages.telemetryPanel.cost_col')}</th>}
        </tr>
      </thead>
      <tbody>
        {rows.map(row => (
          <tr key={row.name}>
            <td className={`${td} text-text truncate max-w-[150px]`}>{label(row.name)}</td>
            <td className={`${td} text-right tabular-nums`}>{fmtNumber(row.turns)}</td>
            <td className={`${td} text-right tabular-nums`}>{fmtAmount(row.credits, unit)}</td>
            {mixed && <td className={`${td} text-right tabular-nums`}>{formatCost(row.usd ?? 0)}</td>}
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function SpendBody({ data }: { data: ChatSpend }) {
  if (data.turns === 0) {
    return <div className="text-[11.5px] text-muted py-1">{i18nT('pages.chat.chatSpend.empty')}</div>
  }
  // A token count no turn reported is a dash, not a zero (the Usage section's rule).
  const tok = (v: number): string => (data.tokens_reported === 0 ? '—' : fmtNumber(v))
  const unit = data.unit
  const mixed = data.usd != null
  return (
    <>
      <div className="grid grid-cols-2 gap-1.5">
        <Stat value={fmtAmount(data.credits, unit)} label={amountLabel(unit)} />
        {data.usd && <Stat value={formatCost(data.usd.credits)} label={i18nT('pages.telemetryPanel.cost_col')} />}
        <Stat value={fmtNumber(data.turns)} label={i18nT('pages.telemetryPanel.turns_col')} />
        <Stat
          value={data.credits_subagents == null ? '—' : fmtAmount(data.credits_subagents, unit)}
          label={i18nT('pages.telemetryPanel.subagents_col')}
          hint={i18nT('pages.telemetryPanel.subagents_col_tip')}
        />
      </div>
      <div className="mt-2">
        <Row label={i18nT('pages.chat.crewLog.field_tokens_input')}>{tok(data.tokens.input)}</Row>
        <Row label={i18nT('pages.chat.crewLog.field_tokens_output')}>{tok(data.tokens.output)}</Row>
        <Row label={i18nT('pages.chat.crewLog.field_tokens_cache_read')}>{tok(data.tokens.cache_read)}</Row>
        <Row label={i18nT('pages.chat.crewLog.field_tokens_cache_write')}>{tok(data.tokens.cache_create)}</Row>
      </div>
      <SplitTable
        testId="chat-spend-by-model"
        nameCol={i18nT('pages.telemetryPanel.model_col')}
        rows={data.by_model}
        unit={unit}
        mixed={mixed}
        label={name => name}
      />
      <SplitTable
        testId="chat-spend-by-agent"
        nameCol={i18nT('pages.telemetryPanel.agent_col')}
        rows={data.by_agent}
        unit={unit}
        mixed={mixed}
        label={name => name || '—'}
      />
      <SplitTable
        testId="chat-spend-by-purpose"
        nameCol={i18nT('pages.telemetryPanel.purpose_col')}
        rows={data.by_purpose}
        unit={unit}
        mixed={mixed}
        label={purposeLabel}
      />
      <div className="text-[10.5px] text-muted leading-snug pt-2">{i18nT('pages.chat.chatSpend.scope_note')}</div>
    </>
  )
}

export function ChatSpendSection({ slot, open, onToggle }: { slot: string; open: boolean; onToggle: () => void }) {
  const { data, error } = useQuery<ChatSpend>({
    queryKey: chatSpendKey(slot),
    queryFn: () => api.usageChatSpend(slot),
    enabled: !!slot,
    refetchOnMount: 'always',
    // A first read of the sub-agent part runs in the background; ask again until it lands.
    refetchInterval: query => (query.state.data?.subagents_pending ? SUBAGENTS_PENDING_POLL_MS : false),
  })
  const message = error ? (error instanceof Error ? error.message : String(error)) : null
  // The header carries the total, the one figure a reader scans a closed section for;
  // a chat billed in both units shows both.
  const summary = data && data.turns > 0
    ? [fmtAmount(data.credits, data.unit), ...(data.usd ? [formatCost(data.usd.credits)] : [])].join(' · ')
    : ''
  return (
    <Section
      id="spend"
      title={i18nT('pages.chat.chatSpend.section_title')}
      summary={summary}
      open={open}
      onToggle={onToggle}
    >
      <ErrorNotice message={message} askAgent className="my-1.5" />
      {data && <SpendBody data={data} />}
    </Section>
  )
}
