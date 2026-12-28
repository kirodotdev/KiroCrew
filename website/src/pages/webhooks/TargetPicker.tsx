import { useMemo, useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'

import { api, type WebhookTarget, type WebhookTargetKind } from '../../api/client'
import { membersRosterQuery } from '../../api/membersQuery'
import { agentRowLabel, type KiroCrewAgent } from '../../components/AgentSelector'
import ErrorNotice from '../../components/ErrorNotice'
import SearchableSelect, { type SearchableSelectOption } from '../../components/SearchableSelect'
import SegmentedControl from '../../components/SegmentedControl'
import { i18nT } from '../../i18n/t'
import { useAppSelector } from '../../store'
import type { ChatSlot } from '../../types'
import { isChatPageSurface } from '../../utils/channelOrigin'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { connectionErrorText } from './connectionText'

/** A chat that can take a message here: the owner's own, on this gateway. A Bot's chat
 *  is left to the Bot choice, which survives the Bot starting a new one. */
function canReceive(slot: ChatSlot): boolean {
  return slot.executor !== 'remote' && !slot.cron_run_read_only
    && slot.agent_kind !== 'member' && isChatPageSurface(slot.surface ?? slot.mode)
}

export function Field({ label, htmlFor, children }: { label: string; htmlFor?: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5">
      {htmlFor
        ? <label htmlFor={htmlFor} className="text-[13px] font-semibold text-text">{label}</label>
        : <span className="text-[13px] font-semibold text-text">{label}</span>}
      {children}
    </div>
  )
}

/** The place a connection or a watch sends to, while a dialog is choosing it. */
export function useTargetPick(from?: WebhookTarget | null) {
  const [kind, setKind] = useState<WebhookTargetKind>(from?.kind ?? 'chat')
  // One pick per kind, so looking at another kind and coming back loses nothing.
  const [picked, setPicked] = useState<Record<WebhookTargetKind, string>>({
    chat: '', bot: '', new: '', ...(from && { [from.kind]: from.id }),
  })

  const slots = useAppSelector(s => s.dashboard.slots)
  const roster = useQuery(membersRosterQuery)
  const agents = useQuery<KiroCrewAgent[]>({
    queryKey: ['agents-installed'],
    queryFn: async () => {
      const rows: unknown = await api.agentsInstalled()
      return Array.isArray(rows) ? rows as KiroCrewAgent[] : []
    },
    enabled: kind === 'new',
  })
  const options = useMemo<SearchableSelectOption[]>(() => {
    if (kind === 'chat') {
      return slots.filter(canReceive).map(s => ({ value: s.key, label: sessionDisplayTitle(s) }))
    }
    const bots = roster.data ?? []
    if (kind === 'bot') return bots.map(b => ({ value: b.slug, label: b.display_name?.trim() || b.name }))
    const botNames = new Set(bots.map(b => b.name))
    return [
      { value: '', label: i18nT('pages.settings.webhooksPanel.default_agent') },
      ...(agents.data ?? []).filter(a => !botNames.has(a.name)).map(a => ({ value: a.name, label: agentRowLabel(a) })),
    ]
  }, [kind, slots, roster.data, agents.data])

  return {
    kind,
    setKind,
    options,
    target: { kind, id: picked[kind] },
    pickId: (value: string) => setPicked(prev => ({ ...prev, [kind]: value })),
    /** False while nothing is picked, or what was picked is gone. */
    ready: kind === 'new' || options.some(o => o.value === picked[kind]),
    error: kind === 'bot' ? connectionErrorText(roster.error) : kind === 'new' ? connectionErrorText(agents.error) : null,
  }
}

function pickText(kind: WebhookTargetKind): string {
  return kind === 'chat'
    ? i18nT('pages.settings.webhooksPanel.pick_chat')
    : i18nT('pages.settings.webhooksPanel.pick_bot')
}

/** Beside a dialog's Create button while it is off: the first thing still to do. */
export function StillNeeded({ field, pick }: { field: string | undefined; pick: ReturnType<typeof useTargetPick> }) {
  const text = field
    ? i18nT('pages.settings.webhooksPanel.still_needed', { name: field })
    : pick.ready ? '' : pickText(pick.kind)
  return <span className="mr-auto min-w-0 self-center text-[12px] text-muted" data-testid="still-needed">{text}</span>
}

/** A chat, a Bot, or a new chat each time; then which one. */
export function TargetPicker({ pick, label }: { pick: ReturnType<typeof useTargetPick>; label: string }) {
  const { kind } = pick
  const placeholder = pickText(kind)
  return (
    <Field label={label}>
      <div>
        <SegmentedControl<WebhookTargetKind>
          segments={[
            { key: 'chat', label: i18nT('pages.settings.webhooksPanel.a_chat') },
            { key: 'bot', label: i18nT('pages.settings.webhooksPanel.a_bot') },
            { key: 'new', label: i18nT('pages.settings.webhooksPanel.target_new') },
          ]}
          value={kind}
          onChange={pick.setKind}
          ariaLabel={label}
          layoutId="webhook-target-kind"
          wrap="hug"
          collapse={false}
        />
      </div>
      <SearchableSelect
        key={kind}
        options={pick.options}
        value={pick.target.id}
        onChange={pick.pickId}
        triggerFallback={kind === 'new' ? undefined : placeholder}
        aria-label={kind === 'new' ? i18nT('pages.channelPage.agent') : placeholder}
        className="w-full"
      />
      {/* No hand-off: what was typed in the dialog would be lost. */}
      <ErrorNotice variant="inline" message={pick.error} />
    </Field>
  )
}
