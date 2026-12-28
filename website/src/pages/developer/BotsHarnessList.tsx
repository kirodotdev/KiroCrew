import { useId, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ChevronDown, ChevronUp } from 'lucide-react'

import { ACP_BACKEND_KAS } from '../../api/acpBackend'
import { api } from '../../api/client'
import type { CrewmateHarnessReadout, MemberRosterRow } from '../../api/client'
import { MEMBERS_ROSTER_QUERY_KEY, membersRosterQuery } from '../../api/membersQuery'
import type { ToolUsePick } from '../../components/agentHarness/useToolUseConfirm'
import { crewDisplayName } from '../../components/AgentSelector'
import { INHERIT_MODEL } from '../../components/crew/crewFields'
import { modelPinsToClear } from '../../components/crew/crewHarnessSave'
import CrewAvatar from '../../components/CrewAvatar'
import ErrorNotice from '../../components/ErrorNotice'
import { HarnessLogo } from '../../components/HarnessLogo'
import InfoTip from '../../components/InfoTip'
import SimpleSelect from '../../components/SimpleSelect'
import { SettingsCard, SettingsGroupHeader } from '../../components/settings'
import { Btn, SearchInput } from '../../components/ui'
import { compareText, joinSentences } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { SlackSwitchSaved } from '../settings/SlackUnsavedMark'

/** Rows shown before "Show more". Collapsed on every visit. */
const COLLAPSED_ROWS = 4
/** "Use default": the record's spelling for no pick of its own. */
const USE_DEFAULT = ''

interface Save { bot: MemberRosterRow; harness: string }

/**
 * Each Bot's own harness pick, one row per Bot: the Bot's Settings page writes the
 * same field. A pick saves at once. *readout* is the owner-only `crewmate_harness`
 * block; a gateway that sends no `pins` cannot say what a Bot picked, so no list
 * renders.
 */
export function BotsHarnessList({ readout, nameOf, blocked, accepts }: {
  readout: CrewmateHarnessReadout | undefined
  nameOf: (value: string) => string
  /** Whether the harness is known not to start here: not installed, or refused. */
  blocked: (value: string) => boolean
  /** Asks first when the harness may run tools unasked; `false` keeps the old pick. */
  accepts: (pick: ToolUsePick) => Promise<boolean>
}) {
  const qc = useQueryClient()
  const listId = useId()
  const rosterQ = useQuery(membersRosterQuery)
  const [filter, setFilter] = useState('')
  const [all, setAll] = useState(false)
  const pins = readout?.pins
  /** Who had a pick when the page opened. It fixes the order, so a row stays put when its pick changes. */
  const [firstPins, setFirstPins] = useState(pins)
  if (!firstPins && pins) setFirstPins(pins)

  const save = useMutation({
    mutationFn: async ({ bot, harness }: Save) => {
      const cleared = await modelPinsToClear(qc, harness, {
        model: bot.model && bot.model !== INHERIT_MODEL ? bot.model : '',
        workerModel: String(bot.worker_model || ''),
      })
      await api.updateKirocrewAgent(bot.name, { acp_backend: harness, ...cleared })
      return cleared
    },
    // A poll already in flight carries the old picks and would land over the new one.
    onMutate: () => qc.cancelQueries({ queryKey: ['acpBackends'] }),
    onSuccess: (cleared, { bot, harness }) => {
      qc.setQueryData<{ crewmate_harness?: CrewmateHarnessReadout }>(['acpBackends'], old => {
        if (!old?.crewmate_harness) return old
        const next = { ...old.crewmate_harness.pins }
        if (harness === USE_DEFAULT) delete next[bot.name]
        else next[bot.name] = harness
        return { ...old, crewmate_harness: { ...old.crewmate_harness, pins: next } }
      })
      qc.setQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY, rows =>
        rows?.map(r => (r.name === bot.name ? { ...r, ...cleared } : r)))
    },
    onSettled: (_cleared, _error, { bot }) => {
      void qc.invalidateQueries({ queryKey: ['acpBackends'] })
      void qc.invalidateQueries({ queryKey: MEMBERS_ROSTER_QUERY_KEY })
      void qc.invalidateQueries({ queryKey: ['agent-resolved-model', bot.name] })
      void qc.invalidateQueries({ queryKey: ['kirocrew-agents'] })
    },
  })

  if (!readout) return null
  const legacy = readout.source === 'legacy'
  const legacyNote = legacy && (
    <div data-testid="bots-harness-legacy" className="flex items-start gap-1.5 text-[13px] leading-relaxed text-text">
      <span>{i18nT('pages.developer.agentBackendTab.bots_legacy_note', { harness: nameOf(readout.harness) })}</span>
      <InfoTip text={i18nT('pages.developer.agentBackendTab.bots_legacy_hint', { setting: 'agent.member_acp_backend' })} placement="top" />
    </div>
  )
  if (!pins) return legacyNote ? <div className="mb-6"><SettingsCard>{legacyNote}</SettingsCard></div> : null
  const hadPick = (bot: MemberRosterRow) => Number(Object.hasOwn(firstPins ?? {}, bot.name))
  const bots = [...(rosterQ.data ?? [])].sort((a, b) =>
    hadPick(b) - hadPick(a) || compareText(crewDisplayName(a), crewDisplayName(b)))
  if (bots.length === 0 && !rosterQ.isError) return null

  const offered = (readout.harnesses ?? []).filter(id => !blocked(id))
  const pinOf = (bot: MemberRosterRow) => (Object.hasOwn(pins, bot.name) ? pins[bot.name] : USE_DEFAULT)
  /** What "Use default" gives a Bot, picked or not: its own settings can keep it on Kiro Agent. */
  const inherited = (bot: MemberRosterRow) =>
    (readout.inherits_kas ?? readout.kept_on_kas)?.includes(bot.name) ? ACP_BACKEND_KAS : readout.harness
  const pick = async (bot: MemberRosterRow, harness: string, opener: string) => {
    if (save.isPending || harness === pinOf(bot)) return
    // "Use default" never asks: that harness was accepted when it became the default.
    if (harness !== USE_DEFAULT && !await accepts({
      harness,
      name: nameOf(harness),
      bot: crewDisplayName(bot),
      returnFocusTo: { get current() { return document.getElementById(opener) } },
    })) return
    save.mutate({ bot, harness })
  }

  const long = bots.length > COLLAPSED_ROWS
  const query = filter.trim().toLowerCase()
  const shown = long && !all
    ? bots.slice(0, COLLAPSED_ROWS)
    : bots.filter(bot => crewDisplayName(bot).toLowerCase().includes(query))
  return (
    <div data-testid="bots-harness-list" className="mb-6">
      <SettingsGroupHeader
        title={i18nT('pages.developer.agentBackendTab.bots_title')}
        description={i18nT('pages.developer.agentBackendTab.bots_scope')}
      />
      <SettingsCard>
        {rosterQ.isError && (
          <ErrorNotice
            variant="inline"
            askAgent
            testId="bots-harness-read-error"
            message={i18nT('pages.developer.agentBackendTab.bots_read_failed')}
          />
        )}
        {legacyNote}
        {long && all && (
          <div>
            <SearchInput
              value={filter}
              onChange={e => setFilter(e.target.value)}
              placeholder={i18nT('pages.developer.agentBackendTab.bots_filter')}
              aria-label={i18nT('pages.developer.agentBackendTab.bots_filter')}
            />
          </div>
        )}
        {shown.map(bot => {
          const label = crewDisplayName(bot)
          const stored = pinOf(bot)
          const mine = save.variables?.bot.name === bot.name
          const value = mine && save.isPending ? save.variables.harness : stored
          // A stored pick Bots cannot run on here stays named; it is never offered.
          const options = [USE_DEFAULT, ...offered, ...(value && !offered.includes(value) ? [value] : [])]
          const selectId = `${listId}-${bot.name}`
          const cleared = mine && save.isSuccess ? save.data : undefined
          return (
            <div key={bot.name} data-testid={`bot-row-${bot.name}`}>
              <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
                <CrewAvatar seed={bot.name} avatar={bot.avatar} size={24} />
                <span className="min-w-0 flex-1 basis-28 break-words text-[13px] font-semibold text-text">{label}</span>
                {cleared && <SlackSwitchSaved />}
                <div className="w-60 max-w-full max-sm:w-full">
                  <SimpleSelect
                    id={selectId}
                    aria-label={i18nT('pages.developer.agentBackendTab.bots_pick_label', { bot: label })}
                    options={options}
                    optionLabels={options.map(id => {
                      if (id === USE_DEFAULT) {
                        return legacy
                          ? i18nT('pages.developer.agentBackendTab.bots_use_legacy', { harness: nameOf(readout.harness) })
                          : i18nT('pages.developer.agentBackendTab.bots_use_default', { harness: nameOf(inherited(bot)) })
                      }
                      return offered.includes(id)
                        ? nameOf(id)
                        : i18nT('pages.membersPage.profile_harness_unavailable_value', { harness: nameOf(id) })
                    })}
                    optionIcons={options.map(id => <HarnessLogo key={id} id={id || inherited(bot)} />)}
                    value={value}
                    busy={save.isPending}
                    onChange={next => void pick(bot, next, selectId)}
                  />
                </div>
              </div>
              {cleared && Object.keys(cleared).length > 0 && (
                <p role="status" data-testid="bot-pick-models" className="m-0 mt-2 text-[12px] text-muted">
                  {joinSentences([
                    'model' in cleared && i18nT('pages.membersPage.profile_harness_model_resets'),
                    'worker_model' in cleared && i18nT('pages.membersPage.profile_harness_worker_resets', { name: label }),
                  ])}
                </p>
              )}
              {/* The server says why: a reply is running, sub-agents are, or a policy
                  refuses the harness. Nothing here is unsaved, so the agent may take it. */}
              {mine && (
                <ErrorNotice
                  className="mt-2"
                  variant="inline"
                  askAgent
                  testId="bot-pick-refused"
                  message={save.error ? save.error.message : null}
                  onDismiss={() => save.reset()}
                />
              )}
            </div>
          )
        })}
        {shown.length === 0 && bots.length > 0 && (
          <div className="text-[13px] text-muted">{i18nT('pages.developer.agentBackendTab.bots_no_match')}</div>
        )}
        {/* The app's full-width footer row (FileChangeChips), words included. */}
        {long && (
          <Btn
            type="button"
            aria-expanded={all}
            onClick={() => { setAll(!all); setFilter('') }}
            className="flex w-full justify-center gap-1 rounded-none border-x-0 border-b-0 text-[12px] font-medium text-muted hover:text-text active:scale-100"
          >
            {all
              ? <><ChevronUp size={13} aria-hidden className="shrink-0" /> {i18nT('components.fileChangeChips.show_less')}</>
              : <><ChevronDown size={13} aria-hidden className="shrink-0" /> {i18nT('components.fileChangeChips.show_more_count', { count: bots.length - COLLAPSED_ROWS })}</>}
          </Btn>
        )}
      </SettingsCard>
    </div>
  )
}
