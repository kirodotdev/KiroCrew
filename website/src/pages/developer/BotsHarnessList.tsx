import { useId, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ChevronDown, ChevronUp, TriangleAlert } from 'lucide-react'

import { ACP_BACKEND_KAS } from '../../api/acpBackend'
import { apiErrorCode } from '../../api/apiError'
import { api } from '../../api/client'
import type { CrewmateHarnessReadout, MemberRosterRow } from '../../api/client'
import { MEMBERS_ROSTER_QUERY_KEY, membersRosterQuery } from '../../api/membersQuery'
import { runsWithoutAsking, type ToolUsePick } from '../../components/agentHarness/useToolUseConfirm'
import { crewDisplayName } from '../../components/AgentSelector'
import CrewAvatar from '../../components/CrewAvatar'
import ErrorNotice from '../../components/ErrorNotice'
import { HarnessLogo } from '../../components/HarnessLogo'
import SimpleSelect from '../../components/SimpleSelect'
import { SettingsCard, SettingsGroupHeader } from '../../components/settings'
import { Btn, SearchInput } from '../../components/ui'
import { useMenuOpensDialog } from '../../hooks/useMenuOpensDialog'
import { compareText, joinSentences } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { SlackSwitchSaved } from '../settings/SlackUnsavedMark'

/** Rows shown before "Show more". Collapsed on every visit. */
const COLLAPSED_ROWS = 4
/** "Default": the record's spelling for no pick of its own. */
const USE_DEFAULT = ''

/** The refusals that name a model of the Bot's own the new harness does not serve, and the field each clears. */
const REFUSED_MODEL: Record<string, 'model' | 'worker_model'> = {
  invalid_model: 'model',
  invalid_worker_model: 'worker_model',
}

/**
 * Save the pick, and clear a model of the Bot's own only when the gateway refuses it
 * on the new harness: only the gateway knows what a Bot inherits and how each harness
 * spells its models. Answers what was cleared.
 */
async function saveHarness(name: string, harness: string) {
  const cleared: { model?: ''; worker_model?: '' } = {}
  for (;;) {
    try {
      await api.updateKirocrewAgent(name, { acp_backend: harness, ...cleared })
      return cleared
    } catch (error) {
      const field = REFUSED_MODEL[apiErrorCode(error)]
      if (!field || field in cleared) throw error
      cleared[field] = ''
    }
  }
}

interface Save { bot: MemberRosterRow; harness: string }

/**
 * Each Bot's own harness pick, one row per Bot: the Bot's Settings page writes the
 * same field. A pick saves at once. *readout* is the owner-only `crewmate_harness`
 * block; a gateway that sends no `pins` cannot say what a Bot picked, so no list
 * renders.
 */
export function BotsHarnessList({ readout, nameOf, harnessOf = value => value, blocked, accepts }: {
  readout: CrewmateHarnessReadout | undefined
  nameOf: (value: string) => string
  /** The harness a choice runs: a harness profile's base, any other id itself. */
  harnessOf?: (value: string) => string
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
  const layer = useMenuOpensDialog()
  const pins = readout?.pins
  /** Who had a pick when the page opened. It fixes the order, so a row stays put when its pick changes. */
  const [firstPins, setFirstPins] = useState(pins)
  if (!firstPins && pins) setFirstPins(pins)

  const save = useMutation({
    mutationFn: ({ bot, harness }: Save) => saveHarness(bot.name, harness),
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
    <div data-testid="bots-harness-legacy" role="note" className="flex items-start gap-2 rounded-lg bg-warn-subtle px-3 py-2 text-[13px] leading-relaxed text-warn-text">
      <TriangleAlert size={14} className="mt-[3px] shrink-0" aria-hidden />
      <span className="min-w-0 [overflow-wrap:anywhere]">{i18nT('pages.developer.agentBackendTab.bots_legacy_note', { harness: nameOf(readout.harness) })}</span>
    </div>
  )
  const noteAlone = legacyNote ? <div className="mb-6"><SettingsCard>{legacyNote}</SettingsCard></div> : null
  if (!pins) return noteAlone
  const hadPick = (bot: MemberRosterRow) => Number(Object.hasOwn(firstPins ?? {}, bot.name))
  const bots = [...(rosterQ.data ?? [])].sort((a, b) =>
    hadPick(b) - hadPick(a) || compareText(crewDisplayName(a), crewDisplayName(b)))
  if (bots.length === 0 && !rosterQ.isError) return noteAlone

  const offered = (readout.harnesses ?? []).filter(id => !blocked(id))
  const pinOf = (bot: MemberRosterRow) => (Object.hasOwn(pins, bot.name) ? pins[bot.name] : USE_DEFAULT)
  /** What "Default" gives a Bot, picked or not: its own settings can keep it on Kiro Agent. */
  const inherited = (bot: MemberRosterRow) =>
    readout.inherits_kas?.includes(bot.name) ? ACP_BACKEND_KAS : readout.harness
  const pick = async (bot: MemberRosterRow, harness: string, opener: string) => {
    const yes = await accepts({
      harness: harnessOf(harness),
      name: nameOf(harness),
      bot: crewDisplayName(bot),
      returnFocusTo: { get current() { return document.getElementById(opener) } },
    })
    // A letter typed on the closed picker picks too, with no list to close.
    layer.disarm()
    if (yes) save.mutate({ bot, harness })
  }

  const choose = (bot: MemberRosterRow, harness: string, opener: string) => {
    if (save.isPending || harness === pinOf(bot)) return
    // "Default" never asks: that harness was accepted when it became the default.
    if (!runsWithoutAsking(harnessOf(harness))) save.mutate({ bot, harness })
    // The question waits for the list to close, so it, not the picker, gets the focus.
    else layer.openLayer(() => void pick(bot, harness, opener))
  }

  const long = bots.length > COLLAPSED_ROWS
  const query = filter.trim().toLowerCase()
  const shown = long && !all
    ? bots.slice(0, COLLAPSED_ROWS)
    : bots.filter(bot => !long || crewDisplayName(bot).toLowerCase().includes(query))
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
                <div className={`w-full ${legacy ? 'sm:w-96' : 'sm:w-72'}`}>
                  <SimpleSelect
                    id={selectId}
                    aria-label={i18nT('pages.developer.agentBackendTab.bots_pick_label', { bot: label })}
                    options={options}
                    optionLabels={options.map(id => {
                      if (id === USE_DEFAULT) {
                        return legacy
                          ? i18nT('pages.developer.agentBackendTab.bots_use_legacy', { harness: nameOf(readout.harness) })
                          // A profile default is named by its own id alone: it is the part that tells
                          // it from its base, and the full "Claude Code · id" is cut off in the trigger.
                          : i18nT('pages.developer.agentBackendTab.bots_use_default', {
                            harness: harnessOf(inherited(bot)) !== inherited(bot) ? inherited(bot) : nameOf(inherited(bot)),
                          })
                      }
                      return offered.includes(id)
                        ? nameOf(id)
                        : i18nT('pages.membersPage.profile_harness_unavailable_value', { harness: nameOf(id) })
                    })}
                    optionIcons={options.map(id => <HarnessLogo key={id} id={harnessOf(id || inherited(bot))} />)}
                    value={value}
                    busy={save.isPending}
                    onChange={next => choose(bot, next, selectId)}
                    onCloseAutoFocus={layer.onCloseAutoFocus}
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
