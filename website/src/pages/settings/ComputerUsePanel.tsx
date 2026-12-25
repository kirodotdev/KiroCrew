import { Suspense, lazy, useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Lock } from 'lucide-react'
import { SettingsSection, SettingsCard, SettingsToggle, SettingsInput, SettingsSelect } from '../../components/settings'
import { Badge, Btn, FormSkeleton } from '../../components/ui'
import { LockedByPolicyBadge, lockedNote } from '../../components/settingRef/LockedByPolicyBadge'
import { api } from '../../api/client'
import type { ComputerUseConfigData, ComputerUseConfigSave, ComputerUsePermissions } from '../../api/client'

import { i18nT } from '../../i18n/t'
import ErrorNotice from '../../components/ErrorNotice'
import AgentSpecNotRewrittenNotice, { agentSpecNotRewritten } from '../../components/AgentSpecNotRewrittenNotice'
import { ComputerUseSetupStatus } from './ComputerUseSetupStatus'
import { SETUP_QUERY_PARAM } from './computerUseSetup'
import { COMPUTER_USE_SETUP_QK, useComputerUseSetupQuery } from '../../hooks/useComputerUseSetup'
import { useDesktopAgentOffered } from '../../hooks/useDesktopAgent'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'

// The setup dialog opens only on a click (or ?setup=1), so it is its own chunk
// rather than part of the Settings page bundle.
const ComputerUseSetupDialog = lazy(() =>
  import('./ComputerUseSetupDialog').then(m => ({ default: m.ComputerUseSetupDialog })),
)

// The desktop agent's setup steps show only in the macOS desktop app that started
// this gateway, so they are their own chunk, and Settings search leaves them out.
const DesktopAgentCard = lazy(() => import('../desktop-agent/DesktopAgentCard'))

const QK = ['computer-use-config']
/** The locked-by-policy note under the enable, which the switch's description points at. */
const LOCKED_NOTE_ID = 'computer-use-locked-note'
/** The locked-by-policy note under Keep the screen awake. */
const KEEP_AWAKE_LOCKED_NOTE_ID = 'keep-screen-awake-locked-note'

const GRANTED = 'granted'
const DARWIN = 'macos'
const WINDOWS = 'windows'
const LINUX = 'linux'

/** Grant states a re-probe cannot change: `granted` is done, and `unsupported`
 *  means there is nothing to grant on this host. `missing` flips when the user
 *  allows the app in System Settings, and `unknown` (a probe that timed out or
 *  could not run) can answer on the next try, so both are polled inside the
 *  bound. No reading is authoritative: macOS attributes a grant to the process that
 *  launched Kiro Crew. */
const TERMINAL_PERM_STATES = new Set([GRANTED, 'unsupported'])

/** The two macOS grants the card shows a row for. */
const POLLED_GRANTS = ['accessibility', 'screen_recording'] as const

/** Permission poll cadence, and the cap on how long it runs.
 *  Bounded because the poll spawns a permission-probe child process on every
 *  tick: an unbounded poll on a host that never reports `granted`
 *  (the documented-normal case) spawns a subprocess every 5s forever, for as long
 *  as the Settings page stays open. 3 minutes is far longer than the round trip
 *  through System Settings, and each Open click starts it again. */
const PERM_POLL_MS = 5000
const PERM_POLL_MAX_MS = 180_000

/** Decide the next poll delay from the config payload. Exported and pure so each
 *  rule is asserted directly, beside the fake-clock tests that drive the panel.
 *
 *  macOS only: there the user grants in System Settings while this page is open.
 *  The Windows probe answers `granted` or `unsupported`, and `unknown` after a
 *  timeout, so polling it would only spawn a probe child every 5s for the bound.
 *  A supported driver only: the unsupported view shows no grant row, and a Mac
 *  whose frameworks did not load reads `unknown` on every probe. Switching the
 *  driver re-reads the payload on its own, so `supported` needs no poll. */
export function permissionPollInterval(
  cfg: Pick<ComputerUseConfigData, 'platform' | 'supported' | 'permissions'> | undefined,
  since: number,
  now: number,
): number | false {
  if (!cfg?.supported || cfg.platform !== DARWIN || !cfg.permissions) return false
  const { permissions } = cfg
  if (POLLED_GRANTS.every(grant => TERMINAL_PERM_STATES.has(permissions[grant]))) return false
  if (since > 0 && now - since >= PERM_POLL_MAX_MS) return false
  return PERM_POLL_MS
}

/** Resolve a numeric draft to the value to PUT, or `null` for "discard the edit".
 *
 *  Exported and pure so the discard rules are asserted directly rather than
 *  through a blur + async-mutation race: an EMPTY (or whitespace-only) field is
 *  a no-op, not a value —
 *  `Number('')` is 0, and clamping 0 to the published range yields the FLOOR, so
 *  select-all-and-retype would transiently save 1 node / 320px.
 */
export function commitNumericDraft(
  raw: string | null,
  current: number,
  bounds: [number, number] | undefined,
): number | null {
  if (raw === null) return null
  const trimmed = raw.trim()
  if (!trimmed) return null
  const parsed = Number(trimmed)
  if (!Number.isInteger(parsed)) return null
  const [low, high] = bounds ?? [parsed, parsed]
  const bounded = Math.min(high, Math.max(low, parsed))
  return bounded === current ? null : bounded
}

/* The panel's long-form copy is NOT held in module-level constants: those are
 * evaluated once at import, which would freeze the boot language. Each string is
 * resolved with `i18nT()` at its single JSX use site, inside the component body,
 * so a language switch re-reads the catalog. */

/**
 * Settings → Computer Use.
 *
 * Two shapes:
 *  1. `supported === false` — the platform has no driver. Reason only, no toggle:
 *     offering a switch that cannot do anything is worse than explaining why.
 *  2. Otherwise the opt-in surface: ONE enable, then the display/limit knobs.
 *
 * The primary enable is NOT a config.json field — the server writes it to the
 * keystone `computer_use.json`, which the agent can neither read nor write. That
 * is why this panel is the only way to turn the feature on.
 */
/** The Setup summary on an unsupported Mac, only when the cause is the
 *  open-source driver choice (not offered on macOS): it offers Continue setup,
 *  whose dialog switches back to the built-in driver. */
function MacUpstreamRecovery({
  onOpenSetup,
  permissions,
  locked,
}: {
  onOpenSetup: () => void
  permissions: ComputerUsePermissions
  locked: boolean
}) {
  const setupQ = useComputerUseSetupQuery()
  const doc = setupQ.data
  // A failed read is not "nothing to recover": say so, with Check again. Rendered
  // here rather than through the status card, whose own query observer would
  // refetch on mount and flip this branch back to pending in a loop.
  if (setupQ.isError && !doc) {
    return (
      <div className="flex flex-wrap items-center gap-3 pt-2" data-testid="cu-mac-recovery-error">
        <ErrorNotice className="flex-1 min-w-[16rem]" askAgent message={i18nT('pages.settings.computerUseSetup.status_load_error')} />
        <Btn onClick={() => void setupQ.refetch()}>{i18nT('pages.settings.computerUseSetup.check_again')}</Btn>
      </div>
    )
  }
  if (!doc || doc.platform !== 'macos' || doc.driver.kind !== 'upstream' || doc.state !== 'unsupported') return null
  return <ComputerUseSetupStatus part="summary" onOpenSetup={onOpenSetup} permissions={permissions} locked={locked} handoff />
}

/**
 * The settings a save is expected to leave, shown until the PUT answers: the patch
 * over `prev`, with `live` merged key by key as the PUT merges it, so saving the
 * switch keeps the frame rate and its choices.
 */
export function optimisticConfig(prev: ComputerUseConfigData, patch: Partial<ComputerUseConfigSave>): ComputerUseConfigData {
  const { live, ...flat } = patch
  return { ...prev, ...flat, ...(live && prev.live ? { live: { ...prev.live, ...live } } : {}) }
}

export function ComputerUsePanel() {
  const qc = useQueryClient()
  const [saveError, setSaveError] = useState('')
  // Numeric fields are edited locally and committed on blur: saving per keystroke
  // would write "1", "12", "120" on the way to 1200 and each of those is a real
  // clamp the server would accept.
  const [draftNodes, setDraftNodes] = useState<string | null>(null)
  const [draftWidth, setDraftWidth] = useState<string | null>(null)
  // Set when the server reports it restarted sessions to apply the enable.
  const [restarted, setRestarted] = useState(false)
  // Set when the enable saved but the agent spec was not rewritten.
  const [specNotRewritten, setSpecNotRewritten] = useState(false)
  // The first-use setup dialog. Its progress lives on the server, so closing it
  // loses nothing.
  const [setupOpen, setSetupOpen] = useState(false)
  // `?setup=1` is how the chat's Set up Computer Use button asks for the
  // dialog: open it once on arrival, then drop the parameter (replace, so Back
  // does not reopen it).
  const [searchParams, setSearchParams] = useSearchParams()
  const setupRequested = searchParams.has(SETUP_QUERY_PARAM)
  useEffect(() => {
    if (!setupRequested) return
    setSetupOpen(true)
    const next = new URLSearchParams(searchParams)
    next.delete(SETUP_QUERY_PARAM)
    setSearchParams(next, { replace: true })
  }, [setupRequested, searchParams, setSearchParams])

  // Start of the poll's wall-clock bound: mount, then each Open click. State, not a
  // ref, so a click after the poll stopped re-renders, and react-query re-reads
  // `refetchInterval` and arms the poll again. A click while it runs leaves the
  // interval as it is, so it adds no probe.
  const [pollSince, setPollSince] = useState(() => Date.now())

  const cfgQ = useQuery<ComputerUseConfigData>({
    queryKey: QK,
    queryFn: api.getComputerUseConfig,
    // Poll ONLY on a supported Mac while a grant is still outstanding, so flipping
    // either switch in System Settings updates its row without a reload, and stop
    // for the states that a retry cannot change (see TERMINAL_PERM_STATES) or once
    // the bound elapses. Each tick spawns a permission-probe child process, so an
    // unbounded poll on a host that legitimately never reports `granted` would
    // spawn one every 5s for as long as the page stays open.
    refetchInterval: q => permissionPollInterval(q.state.data, pollSince, Date.now()),
  })

  const saveMut = useMutation({
    mutationFn: (patch: Partial<ComputerUseConfigSave>) => api.saveComputerUseConfig(patch),
    onMutate: async patch => {
      await qc.cancelQueries({ queryKey: QK })
      const prev = qc.getQueryData<ComputerUseConfigData>(QK)
      if (prev) qc.setQueryData<ComputerUseConfigData>(QK, optimisticConfig(prev, patch))
      setRestarted(false)
      return { prev }
    },
    onSuccess: data => {
      // The server restarts sessions when the enable FLIPS, because kiro-cli
      // caches its tool list per session. Say so — an unexplained session reset
      // reads as a crash, and a user who is not told will still wonder why the
      // tools did not show up.
      if ((data?.sessions_reset ?? 0) > 0) setRestarted(true)
      // Only a save that changed the enable carries the verdict; any other save
      // leaves the last one standing, since the spec is still what it was.
      if (data && 'agent_spec_rewritten' in data) setSpecNotRewritten(agentSpecNotRewritten(data))
    },
    onError: (_err, _vars, ctx) => {
      if (ctx?.prev) qc.setQueryData<ComputerUseConfigData>(QK, ctx.prev)
      setSaveError(i18nT('pages.settings.computerUsePanel.could_not_save_computer_use_settings'))
    },
    onSettled: (_data, _err, patch) => {
      void qc.invalidateQueries({ queryKey: QK })
      // The setup card reads its own document, which the enable switch changes
      // (off <-> the setup state), so it must be read again too.
      if (patch && 'enabled' in patch) void qc.invalidateQueries({ queryKey: COMPUTER_USE_SETUP_QK })
      // The desktop agent's State carries the screenshot leaf (and Computer Use itself).
      if (patch && ('desktop_agent_screenshots' in patch || 'enabled' in patch)) void qc.invalidateQueries({ queryKey: DESKTOP_AGENT_STATE_QUERY_KEY })
    },
  })

  const cfg = cfgQ.data
  const busy = saveMut.isPending
  const desktopAgentOffered = useDesktopAgentOffered()
  // An LTS build ignores the local opt-in; the enable is shown greyed out.
  const locked = cfg?.locked_by_policy === true
  // No policy term can lift the lock: the note names the edition, not a policy.
  const editionLock = locked && cfg?.locked_by_edition === true
  // A policy can forbid keeping the screen awake while Computer Use stays allowed.
  const keepAwakeLocked = cfg?.keep_screen_awake_locked_by_policy === true
  const save = (patch: Partial<ComputerUseConfigSave>) => {
    setSaveError('')
    saveMut.mutate(patch)
  }
  // Commit a numeric draft (see commitNumericDraft): clamped to the
  // server-published bound rather than sending an out-of-range value the PUT would
  // 400 on, and an empty / unparseable / unchanged draft is discarded — which
  // snaps the field back to the persisted value.
  const commit = (key: 'max_tree_nodes' | 'screenshot_max_px', raw: string | null, clear: () => void) => {
    clear()
    if (!cfg) return
    const bounded = commitNumericDraft(raw, cfg[key], cfg.limits?.[key])
    if (bounded !== null) save({ [key]: bounded })
  }

  // Platform tag on the section header, shown in EVERY state (loading, error,
  // supported, unsupported), so it states the platform reality up front rather
  // than only in the unsupported-host reason text.
  //
  // Both supported platforms drive the full tool set, but they differ in a way the
  // operator has to know BEFORE enabling: on macOS an element-addressed action is
  // delivered per-process, while Windows has no per-process input at all — so a
  // keystroke there takes the operator's keyboard focus, and only a click the agent
  // names as a real-cursor one moves their cursor. The badge names that, because it
  // is the operator's own machine and nothing else on this panel would tell them.
  //
  // Until `cfg` loads the platform is UNKNOWN, and no badge is shown for it. The
  // macOS-only wording is not a conservative fallback, it is a false statement on two
  // of the three platforms: a Windows operator who hits the error branch would be told
  // the feature is macOS-only and stop, and a Linux one would read the same claim
  // beside a reason that says otherwise. An absent badge withholds a fact; a wrong one
  // ends the operator's attempt. `cfg` is also read in the pre-`cfg` states below,
  // hence the optional chain.
  const platformBadge = (() => {
    if (!cfg?.supported) return undefined
    if (cfg.platform === WINDOWS) {
      return <Badge variant="muted">{i18nT('pages.settings.computerUsePanel.takes_focus_and_cursor')}</Badge>
    }
    if (cfg.platform === DARWIN) {
      return <Badge variant="muted">{i18nT('pages.settings.computerUsePanel.macos_only')}</Badge>
    }
    return undefined
  })()

  // A failed re-read while an answer is already held (the read after a save, as
  // the gateway restarts sessions) leaves the form up, as the Mac recovery card's
  // `isError && !doc` does; only a read that never answered is an error page.
  if (cfgQ.isError && !cfg) {
    return (
      <SettingsSection title={i18nT('pages.settings.computerUsePanel.computer_use')} badge={platformBadge}>
        <SettingsCard>
          <div className="flex flex-wrap items-center gap-3">
            <ErrorNotice
              className="flex-1 min-w-[16rem]"
              message={i18nT('pages.settings.computerUsePanel.could_not_load_computer_use_settings')}
              askAgent
            />
            {/* Retry stays beside the notice: a refetch is the cheap first move,
                the hand-off is for when it keeps failing. */}
            <Btn onClick={() => cfgQ.refetch()}>{i18nT('pages.settings.computerUsePanel.retry')}</Btn>
          </div>
        </SettingsCard>
      </SettingsSection>
    )
  }

  if (!cfg) {
    return (
      <SettingsSection title={i18nT('pages.settings.computerUsePanel.computer_use')} badge={platformBadge}>
        <SettingsCard><FormSkeleton rows={['toggle', 'field', 'field']} /></SettingsCard>
      </SettingsSection>
    )
  }

  // A re-read that failed while the page holds the last answer: whichever view that
  // answer shows stays, with this notice and Retry at the top of its section. The
  // notice says the shown values are the last ones read, not that nothing loaded.
  // Each view says whether it may hand off: only the form holds drafts.
  const rereadFailed = (askAgent: boolean) =>
    cfgQ.isError ? (
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <ErrorNotice
          className="flex-1 min-w-[16rem]"
          message={i18nT('pages.sessionsTab.could_not_refresh')}
          askAgent={askAgent}
          testId="cu-reread-error"
        />
        <Btn onClick={() => cfgQ.refetch()}>{i18nT('pages.settings.computerUsePanel.retry')}</Btn>
      </div>
    ) : null

  if (!cfg.supported) {
    return (
      <SettingsSection title={i18nT('pages.settings.computerUsePanel.computer_use')} badge={platformBadge}>
        {/* This view has no field to type in, so the notice offers the hand-off. */}
        {rereadFailed(true)}
        <SettingsCard>
          <div className="text-[13px] text-muted">
            {cfg.reason || i18nT('pages.settings.computerUsePanel.computer_use_not_available', { platform: cfg.platform })}
          </div>
          {/* The open-source driver chosen on a Mac, where it is not offered: the
              setup dialog's Use the built-in driver is the way back, so keep it
              reachable here (and through ?setup=1). */}
          {cfg.platform === DARWIN && (
            <MacUpstreamRecovery onOpenSetup={() => setSetupOpen(true)} permissions={cfg.permissions} locked={locked} />
          )}
        </SettingsCard>
        {setupOpen && cfg.platform === DARWIN && (
          <Suspense fallback={null}>
            <ComputerUseSetupDialog open={setupOpen} onOpenChange={setSetupOpen} config={cfg} />
          </Suspense>
        )}
      </SettingsSection>
    )
  }

  return (
    <>
      {/* No hand-off: `draftNodes` / `draftWidth` are live numeric drafts. A
          hand-off click blurs the field, which commits the draft and STARTS the
          save — if that save then fails after the navigation has unmounted this
          panel, the typed limit is gone with nothing on screen to say so. */}
      <ErrorNotice message={saveError} className="mb-4 animate-rise" />

      {/* A hand-edited keystone whose app lists could not be parsed. The page
          renders anyway — on purpose, because this is the only UI that can repair
          the file — but it must SAY so: the lists below come back empty in this
          state, and an empty allow-list otherwise reads as "no restriction
          configured", which is the opposite of what the operator wrote.
          No hand-off: the `draftNodes` / `draftWidth` fields below share this
          panel — the navigation would unmount a half-typed limit. */}
      <ErrorNotice
        message={cfg.policy_error ? i18nT('pages.settings.computerUsePanel.the_app_lists_in_computer_use_json_could_not_be') : null}
        className="mb-4 animate-rise"
      />

      {/* One card, like Settings > Browser: the switch, the status in a few
          words and ONE primary action for the current state. */}
      <SettingsSection title={i18nT('pages.settings.computerUsePanel.computer_use')} badge={platformBadge}>
        {/* No hand-off: the `draftNodes` / `draftWidth` fields in this section are
            live numeric drafts; the navigation would unmount a half-typed limit. */}
        {rereadFailed(false)}
        <SettingsCard>
          <div data-testid="cu-main-card">
            <SettingsToggle
              label={i18nT('pages.settings.computerUsePanel.enable_computer_use')}
              hint={i18nT('pages.settings.computerUsePanel.let_the_agent_read_desktop_app_windows_through_a')}
              checked={cfg.enabled}
              onChange={v => save({ enabled: v })}
              disabled={busy || locked}
              describedBy={locked ? LOCKED_NOTE_ID : undefined}
            />
            {/* Outside the toggle row, so it is not dimmed with the disabled switch. */}
            {locked && (
              <div id={LOCKED_NOTE_ID} className="flex items-center gap-2 text-[12px] text-muted" data-testid="computer-use-locked-note">
                <LockedByPolicyBadge edition={editionLock} />
                <span>{lockedNote(editionLock)}</span>
              </div>
            )}
            <ComputerUseSetupStatus part="summary" onOpenSetup={() => setSetupOpen(true)} permissions={cfg.permissions} locked={locked} />
            {/* No hand-off: the limit fields under More hold drafts that commit on blur. */}
            {specNotRewritten && <AgentSpecNotRewrittenNotice className="pt-1" askAgent={false} />}
            {restarted && (
              <div className="pt-1 text-[13px] text-muted animate-rise">
                {specNotRewritten
                  ? i18nT('pages.settings.computerUsePanel.your_chat_sessions_were_restarted')
                  : i18nT('pages.settings.computerUsePanel.your_chat_sessions_were_restarted_so_this_takes')}
              </div>
            )}
          </div>
        </SettingsCard>
      </SettingsSection>
      {setupOpen && (
        <Suspense fallback={null}>
          <ComputerUseSetupDialog open={setupOpen} onOpenChange={setSetupOpen} config={cfg} />
        </Suspense>
      )}

      {desktopAgentOffered && (
        <Suspense fallback={null}>
          <DesktopAgentCard
            computerUseOn={cfg.enabled}
            permissions={cfg.permissions}
            configReadAt={cfgQ.dataUpdatedAt}
            saving={busy}
            onSave={save}
            computerUseLocked={locked}
            onOpenSystemSettings={() => setPollSince(Date.now())}
          />
        </Suspense>
      )}

      {/* The one main control an ordinary user changes. */}
      <div className="mt-3">
        <SettingsCard>
          <SettingsToggle
            label={i18nT('pages.settings.computerUsePanel.attach_screenshots')}
            description={i18nT('pages.settings.computerUsePanel.also_capture_the_target_window_and_pass_its_file_summary')} hint={i18nT('pages.settings.computerUsePanel.also_capture_the_target_window_and_pass_its_file')}
            checked={cfg.attach_screenshot}
            onChange={v => save({ attach_screenshot: v })}
            disabled={busy}
          />
        </SettingsCard>
      </div>

      {/* Everything else, collapsed by default. */}
      <SettingsSection title={i18nT('pages.settings.computerUsePanel.more_title')} collapsible>
        <SettingsCard>
          <div data-testid="cu-more">
            <p className="m-0 pb-2 text-[13px] text-muted">{i18nT('pages.settings.computerUsePanel.computer_use_lets_the_agent_read_any_app_window')}</p>
            {cfg.platform === WINDOWS && (
              <p className="m-0 pb-2 text-[13px] text-muted">{i18nT('pages.settings.computerUsePanel.on_windows_keystrokes_take_your_keyboard_focus')}</p>
            )}
            {cfg.platform === LINUX && (
              <p className="m-0 pb-2 text-[13px] text-muted">{i18nT('pages.settings.computerUsePanel.on_linux_keystrokes_take_your_keyboard_focus')}</p>
            )}
            {/* Owner-only, default off: it also holds off the screen saver and its lock. */}
            {/* no-config-key: keystone computer_use.json field, not a config path */}
            <SettingsToggle
              label={i18nT('pages.settings.computerUsePanel.keep_the_screen_awake_while_computer_use_runs')}
              description={i18nT('pages.settings.computerUsePanel.keeps_the_display_on_while_the_agent_drives_your_summary')}
              hint={i18nT('pages.settings.computerUsePanel.keeps_the_display_on_while_the_agent_drives_your')}
              checked={cfg.keep_screen_awake}
              onChange={v => save({ keep_screen_awake: v })}
              disabled={busy || keepAwakeLocked}
              describedBy={keepAwakeLocked ? KEEP_AWAKE_LOCKED_NOTE_ID : undefined}
            />
            {keepAwakeLocked && (
              <div id={KEEP_AWAKE_LOCKED_NOTE_ID} className="flex items-center gap-2 pb-2 text-[12px] text-muted" data-testid="keep-screen-awake-locked-note">
                <LockedByPolicyBadge />
                <span>{lockedNote()}</span>
              </div>
            )}
            {/* Purely visual, and only where it can draw (macOS and Windows). */}
            {cfg.cursor_motion_supported && (
              <SettingsToggle
                label={i18nT('pages.settings.computerUsePanel.show_cursor_motion')}
                hint={i18nT('pages.settings.computerUsePanel.draw_a_cursor_that_glides_to_each_target_and_pul')}
                checked={cfg.cursor_motion}
                onChange={v => save({ cursor_motion: v })}
                disabled={busy}
              />
            )}
            {/* The owner's live view: a display preference in config.json, never an enable. */}
            {cfg.live && (
              <>
                <SettingsToggle
                  label={i18nT('pages.settings.computerUsePanel.live_view')}
                  description={i18nT('pages.settings.computerUsePanel.live_view_summary')}
                  configKey="computer_use.live.enabled"
                  checked={cfg.live.enabled}
                  onChange={v => save({ live: { enabled: v } })}
                  disabled={busy}
                />
                {cfg.live.enabled && (
                  <SettingsSelect
                    label={i18nT('pages.settings.browserPanel.max_fps_label')}
                    configKey="computer_use.live.max_fps"
                    value={String(cfg.live.max_fps)}
                    options={cfg.live.max_fps_choices.map(String)}
                    optionLabels={cfg.live.max_fps_choices.map(n => i18nT('pages.settings.browserPanel.fps_value', { fps: n }))}
                    onChange={v => save({ live: { max_fps: Number(v) } })}
                    disabled={busy}
                  />
                )}
              </>
            )}
            <SettingsInput
              label={i18nT('pages.settings.computerUsePanel.max_tree_nodes')}
              aria-label={i18nT('pages.settings.computerUsePanel.max_tree_nodes')}
              hint={i18nT('pages.settings.computerUsePanel.how_many_controls_one_window_reading_returns_a_w')}
              type="number"
              value={draftNodes ?? String(cfg.max_tree_nodes)}
              onChange={setDraftNodes}
              onBlur={() => commit('max_tree_nodes', draftNodes, () => setDraftNodes(null))}
              disabled={busy}
            />
            <SettingsInput
              label={i18nT('pages.settings.computerUsePanel.screenshot_width')}
              aria-label={i18nT('pages.settings.computerUsePanel.screenshot_width')}
              hint={i18nT('pages.settings.computerUsePanel.longest_edge_of_the_screenshot_in_pixels_smaller')}
              type="number"
              value={draftWidth ?? String(cfg.screenshot_max_px)}
              onChange={setDraftWidth}
              onBlur={() => commit('screenshot_max_px', draftWidth, () => setDraftWidth(null))}
              disabled={busy}
            />
            <ComputerUseSetupStatus
              part="details"
              onOpenSetup={() => setSetupOpen(true)}
              onOpenSystemSettings={() => setPollSince(Date.now())}
              permissions={cfg.permissions}
            />
          </div>
        </SettingsCard>
      </SettingsSection>

      <p className="flex items-center gap-1.5 mt-4 mb-0 text-[12px] text-muted" data-testid="cu-privacy-footer">
        <Lock size={12} className="shrink-0" aria-hidden />
        {i18nT('pages.settings.computerUsePanel.privacy_footer')}
      </p>
    </>
  )
}
