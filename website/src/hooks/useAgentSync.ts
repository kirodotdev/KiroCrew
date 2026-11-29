import { useEffect, useMemo, useState } from 'react'
import { useSelector } from 'react-redux'
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import { selectSlotsWithLiveLastTs } from '../store/slotLastTs'
import { coordinatorTarget, nativeTarget } from '../types/approvalTarget'
import type { ApprovalTarget } from '../types'
import { agentOrDefaultLabel } from '../utils/agentLabel'
import { sessionDisplayTitle } from '../utils/sessionDisplayTitle'
import { defaultAgentQuery } from '../api/defaultAgentQuery'
import { recencyEpoch } from '../components/commandPalette/providers/recentsProvider'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'
import { sliceCodePoints } from '../utils/codePoints'
import { pollWhileVisible } from '../lib/pollWhileVisible'

export interface AgentSource {
  id: string
  name: string
  label: string
  kind: 'slot' | 'cron' | 'spawn'
  running: boolean
  detail: string
  /** Real latest message preview for chat slots (empty for crons/spawns) */
  lastMessage?: string
  /** True when the session is waiting for user input */
  waitingForInput?: boolean
  /** Pending tool approval blocking the session, if any */
  /** `target` names the request the scene decides; null when the slot sent
   *  no owner-bound identity for it, and then nothing decides it. */
  /** `rejectOnly`: a first-use AWS card, whose account and role only the chat's own card shows. */
  pendingApproval?: { tool: string; requestId: string; target: ApprovalTarget | null; rejectOnly?: boolean } | null
}

const MAX_AGENTS = 8
const CRON_POLL_MS = 5000
const SPAWN_POLL_MS = 3000

function shortName(s: string, max = 45): string {
  if (s.length <= max) return s
  return sliceCodePoints(s, 0, max - 1) + '…'
}

export function useAgentSync() {
  const slots = useSelector(selectSlotsWithLiveLastTs)
  const [extras, setExtras] = useState<AgentSource[]>([])
  // Slots created before the default was stamped into metadata at creation
  // carry agent:'' — label them with the default custom agent (a template),
  // the agent such a slot actually runs, falling back to the literal 'default'
  // until the fetch lands. Deliberately NOT useAgents(0): that hook reads the
  // whole execution-choice catalog (see its docstring), and this view-only
  // surface needs only the one name. The shared ['default-agent'] query reads
  // GET /api/config/default-agent — no lock, no write — and useWebSocket's
  // refresh invalidation keeps a long-lived Worlds/popout surface from pinning
  // a stale name after the default changes.
  const { data: defaultAgentData } = useQuery({ ...defaultAgentQuery, select: d => d.default_template })
  const defaultAgent = defaultAgentData ?? ''

  // `langGen` (read with `void` below) keys the memo on the language, so an
  // untitled slot's localized "Untitled session" re-resolves on a switch.
  const langGen = useLanguageGeneration()
  const slotAgents = useMemo<AgentSource[]>(() => (void langGen, [...slots])
    .sort((a, b) => recencyEpoch(b) - recencyEpoch(a))
    .map(sl => ({
    id: 'slot-' + sl.key, name: shortName(sessionDisplayTitle(sl)),
    label: agentOrDefaultLabel(sl.agent, defaultAgent, sl.agent_kind), kind: 'slot' as const,
    running: sl.running, detail: sl.messages + ' msgs',
    lastMessage: sl.last_message || '',
    waitingForInput: !!sl.waiting_for_input,
    pendingApproval: sl.pending_approval_info
      ? { tool: sl.pending_approval_info.tool, requestId: sl.pending_approval_info.request_id,
          rejectOnly: sl.pending_approval_info.aws_first_use === '1',
          target: sl.pending_approval_info.origin === 'native'
            ? nativeTarget(sl.pending_approval_info.request_id, sl.key, sl.pending_approval_info.request_mid)
            : sl.pending_approval_info.origin === 'coordinator'
              ? coordinatorTarget(sl.pending_approval_info.request_id, sl.key, sl.pending_approval_info.request_instance)
              : null }
      : null,
  })), [slots, defaultAgent, langGen])

  useEffect(() => {
    let cancelled = false
    let cronBusy = false
    let spawnBusy = false
    let cronResult: AgentSource[] = []
    let spawnResult: AgentSource[] = []
    const update = () => { if (!cancelled) setExtras([...cronResult, ...spawnResult]) }

    // One read of each at a time: a slow answer is not overtaken by the next tick.
    const pollCron = async () => {
      if (cronBusy) return
      cronBusy = true
      try {
        const cronData = await api.crons()
        const jobs = Array.isArray(cronData.jobs) ? cronData.jobs : []
        cronResult = jobs.filter(c => c.enabled || c.is_running === true).slice(0, 3).map(cr => ({
          id: 'cron-' + cr.id, name: shortName(cr.name || cr.id),
          label: 'cron', kind: 'cron' as const,
          running: cr.is_running === true, detail: cr.schedule,
        }))
      } catch { /* ignore */ }
      cronBusy = false
      update()
    }

    const pollSpawn = async () => {
      if (spawnBusy) return
      spawnBusy = true
      try {
        const spawnData = await api.spawnList()
        const children = Array.isArray(spawnData.agents) ? spawnData.agents : []
        spawnResult = children.filter(s => !s.done).slice(0, 3).map(sp => ({
          id: 'spawn-' + sp.id, name: shortName(sp.task, 45),
          label: 'spawn', kind: 'spawn' as const,
          running: !sp.done, detail: sp.done ? 'done' : 'running',
        }))
      } catch { /* ignore */ }
      spawnBusy = false
      update()
    }

    void pollCron(); void pollSpawn()
    const stopCron = pollWhileVisible(() => { void pollCron() }, CRON_POLL_MS)
    const stopSpawn = pollWhileVisible(() => { void pollSpawn() }, SPAWN_POLL_MS)
    return () => { cancelled = true; stopCron(); stopSpawn() }
  }, [])

  const agents = useMemo(() => [...slotAgents, ...extras].slice(0, MAX_AGENTS), [slotAgents, extras])
  return { agents, maxAgents: MAX_AGENTS }
}
