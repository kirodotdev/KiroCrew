/**
 * The restart card (`restart.gateway`): the gateway's one pending card for every
 * change that waits for a restart, shown in each chat that asked.
 *
 * The shell draws the joined changes (per asking chat, `RestartCardRows`) and the
 * gateway's Restart row (or its "Can't restart here" row, which leaves the card with
 * no Apply). The press shows no "Work is still running" dialog, so the line just
 * above the buttons (`RestartCardBody`, the kind's `Option`) lists what it would
 * cut: the owner-gated `GET /api/restart` census, read live while the card waits,
 * its first five holders and a count of the rest (`runningNowLine`), a chat named by
 * its title. Apply waits for the first read (`useRestartCensus`); a read that fails
 * says so, with Retry, so "could not check" never reads as "nothing running". Holder
 * names never ride on the card itself, which every client receives. Once pressed the card reads
 * Restarting until the next boot writes `result.restart`, then Restarted; a restart
 * that did not follow the press reads Didn't restart, with the gateway's reason. A
 * press whose restart never reported back, read back at a later start
 * (`code: restarted_later`), says which settings changed and how to apply the rest.
 */
import { useQuery } from '@tanstack/react-query'
import { i18nT } from '../i18n/t'
import { fmtList } from '../i18n/format'
import { cardsApi, type Card } from '../api/cards'
import { useAppSelector } from '../store'
import { Btn } from '../components/ui'
import ErrorNotice from '../components/ErrorNotice'
import { slotRowByKey } from '../store/slotIndex'
import { sessionDisplayTitle } from '../utils/sessionDisplayTitle'
import { holdersList, namesAChat, type HolderName } from '../utils/workInFlight'
import type { KindBodyProps } from './kindBodies'

/** `GET /api/restart`, shared by every restart card on screen. */
export const RESTART_CENSUS_QUERY_KEY = ['restart-census'] as const
/** How often a waiting card reads again what a restart would cut. */
export const RESTART_CENSUS_REREAD_MS = 10_000

/** Whether the gateway can restart in place: its plan ends in the restart step. */
export function restartApplies(card: Pick<Card, 'plan'>): boolean {
  return card.plan.apply.some(s => s.method.toUpperCase() === 'POST' && s.path === '/api/restart')
}

/** Pressed, and the next boot has not reported back yet. */
export function isRestarting(card: Pick<Card, 'status' | 'result'>): boolean {
  return card.status === 'applied' && !card.result?.restart
}

/** The joined settings the new process does not read as the card set them. */
function unsetLabels(card: Pick<Card, 'result'>): string[] {
  return (card.result?.restart?.checks ?? []).filter(c => !c.ok).map(c => c.label)
}

/** The settings were written but no restart followed the press. */
function notRestarted(card: Pick<Card, 'status' | 'result'>): boolean {
  return card.status === 'applied' && card.result?.restart?.restarted === false
}

/** Whether the press is over short of its aim: no restart, or a joined setting did not take. */
export function restartedShort(card: Pick<Card, 'status' | 'result'>): boolean {
  return notRestarted(card) || (card.status === 'applied' && unsetLabels(card).length > 0)
}

/** The code of a card whose restart never reported back, read back at a later start. */
export const RESTARTED_LATER = 'restarted_later'

/** A later start's line: which settings changed, and how to apply the rest. */
function restartedLaterSummary(card: Pick<Card, 'result'>): string {
  const checks = card.result?.restart?.checks ?? []
  const set = checks.filter(c => c.ok).map(c => c.label)
  const unset = unsetLabels(card)
  if (unset.length === 0) return i18nT('components.changeCards.result_restarted_later', { labels: fmtList(set) })
  if (set.length === 0) return i18nT('components.changeCards.result_restarted_later_none', { labels: fmtList(unset) })
  return i18nT('components.changeCards.result_restarted_later_unset', { set: fmtList(set), unset: fmtList(unset) })
}

/** A finished restart card's one line: Restarting, Restarted, what did not take, or
 *  Didn't restart and why. */
export function restartSummary(card: Pick<Card, 'status' | 'result'>): string {
  if (isRestarting(card)) return i18nT('components.changeCards.result_restarting')
  if (notRestarted(card)) {
    return i18nT('components.changeCards.result_not_restarted', { reason: card.result?.restart?.reason ?? '' })
  }
  if (card.result?.restart?.code === RESTARTED_LATER) return restartedLaterSummary(card)
  const unset = unsetLabels(card)
  return unset.length > 0
    ? i18nT('components.changeCards.result_restarted_unset', { labels: fmtList(unset) })
    : i18nT('components.changeCards.result_restarted')
}

/** The census of a live restart card, and whether Apply waits for its first read.
 *  Every card on screen shares one read; any other card reads nothing. */
export function useRestartCensus(card: Pick<Card, 'kind' | 'status' | 'plan'>) {
  const live = card.kind === 'restart.gateway' && card.status === 'pending' && restartApplies(card)
  const census = useQuery({
    queryKey: RESTART_CENSUS_QUERY_KEY,
    queryFn: cardsApi.restartCensus,
    enabled: live,
    refetchInterval: live ? RESTART_CENSUS_REREAD_MS : false,
    retry: false,
    // The gateway is on this computer: a browser that calls itself offline still
    // reaches it, and a paused read would hold Apply with nothing said.
    networkMode: 'always',
  })
  return { live, census, holdsApply: live && census.isPending }
}

export function RestartCardBody({ card }: KindBodyProps) {
  const { live, census } = useRestartCensus(card)
  const slots = useAppSelector(s => s.dashboard.slots)
  // A chat's holder is named by its slot key; the reader knows the chat by its title, and
  // one with no chat in the list (a background job's own slot) reads by its kind alone.
  const nameOf: HolderName = h => {
    if (!namesAChat(h)) return h.name
    const row = slotRowByKey(slots, h.name)
    return row ? sessionDisplayTitle(row) : ''
  }
  if (live && census.isError) {
    // The gateway's own reason (a policy file it could not read answers 409) is the
    // message; with none, the sentence says only that the read failed.
    const failed = i18nT('components.changeCards.restart_census_failed')
    const reason = census.error instanceof Error ? census.error.message.trim() : ''
    return (
      // No hand-off: the card sits beside the chat's unsent draft, which a hand-off would leave.
      <ErrorNotice impact="partial" className="mt-3" testId="change-card-restart-census-failed"
        title={reason ? failed : undefined} message={reason || failed}
        actions={(
          <Btn type="button" className="px-2 py-0.5 text-[12px]" onClick={() => { void census.refetch() }} data-testid="change-card-restart-census-retry">
            {i18nT('components.changeCards.restart_census_retry')}
          </Btn>
        )} />
    )
  }
  if (live && census.isPending) {
    // Says why Apply waits: the first read of running work has not answered yet.
    return (
      <p className="m-0 mt-3 text-[13px] leading-5 text-muted" data-testid="change-card-restart-checking">
        {i18nT('components.changeCards.restart_census_checking')}
      </p>
    )
  }
  const work = census.data
  // Says what the press does to that work: the forced restart stops it.
  const listed = live && work ? holdersList(work.holders, work.holdersMore, nameOf) : ''
  const running = listed ? i18nT('components.changeCards.restart_stops', { holders: listed }) : ''
  if (!running) return null
  return (
    <p className="m-0 mt-3 text-[13px] leading-5 text-text" data-testid="change-card-restart-running">
      {running}
    </p>
  )
}
