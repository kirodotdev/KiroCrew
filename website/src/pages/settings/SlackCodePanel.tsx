/**
 * Settings → Slack → Slack Code: the registered Slack Code switches (Agent
 * sessions, Code channels and Slack tools for your agents; see `slackCodeSwitches`), the code-channel defaults (folder /
 * agent / model / effort), and the "Update your Slack app" panel.
 *
 * The draft lives in `SlackPanel`; this module owns the shape of the Slack Code
 * slice of it, how it is read from the GET and written to the PUT, and how it
 * renders. A switch saves when it is flipped; the defaults wait for the page's
 * Save button.
 */
import { Suspense, lazy } from 'react'
import { Trans } from 'react-i18next'
import { AlertTriangle, CheckCircle2, Info } from 'lucide-react'
import { SettingsSection, SettingsCard, SettingsToggle } from '../../components/settings'
import { Badge } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import type { SlackCapability, SlackConfigData, SlackConfigSave } from '../../api/client'
import { i18nT } from '../../i18n/t'
import { SlackManifestUpdate, useInstallRecheckFailed, useSlackManifestStatus } from './SlackManifestUpdate'
import { SLACK_CODE_SWITCHES } from './slackCodeSwitches'
import { SlackSwitchSaved } from './SlackUnsavedMark'
import type { SlackCodeDraft, SlackCodeFlip } from './slackCodeDraft'
import { SLACK_CODE_GUIDE_URL, tipDocHref } from '../../utils/docsLink'

/** The Connections guide: its opening section says how the gallery is turned back on. */
const CONNECTIONS_GUIDE_URL = tipDocHref('connections.md') ?? undefined

export { slackCodeDraftFrom, slackCodePayload, type SlackCodeDraft, type SlackCodeFlip } from './slackCodeDraft'

const SlackCodeChannelDefaults = lazy(() => import('./SlackCodeChannelDefaults'))

/** Install readings that leave no update steps to do. */
const NO_UPDATE_STEPS = new Set(['up_to_date', 'feature_disabled'])

/** Whether a SAVED toggle can run: it also needs the installed app to hold the
 *  feature's scope, and Slack not to have refused it. Only what the "Update
 *  your Slack app" panel below does not already say: that the app is prepared.
 *  A missing scope, a workspace without the feature, a rejected or refused
 *  token and an unread install are the panel's status, with its detail and
 *  steps, so they are not repeated here. */
function CapabilityLine({ capability, updatePending }: { capability?: SlackCapability; updatePending: boolean }) {
  if (!capability) return null
  // The app can hold the scope while its manifest still lacks the feature: the
  // update panel then says it needs an update, so "prepared" would contradict it.
  if (capability.available && !updatePending) {
    return (
      <div className="flex items-center gap-1.5 text-[12px] text-ok mt-1" data-testid="slack-capability" data-available="true">
        <CheckCircle2 size={12} className="flex-none" /> {i18nT('pages.settings.slackPanel.slackCode.cap_active')}
      </div>
    )
  }
  // A token-type refusal is the update panel's to state, with which token to
  // paste; repeating it here would put two verdicts on the page.
  return null
}

export function SlackCodeSection({ data, draft, saved, onChange, onFlip, savedSwitch, readOnly, manifestText }: {
  data: SlackConfigData
  draft: SlackCodeDraft
  /** The slice as saved, so the defaults card can mark a pick that is not. */
  saved: SlackCodeDraft
  /** A defaults pick: kept in the draft until the page's Save button. */
  onChange: (patch: Partial<SlackCodeDraft>) => void
  /** A switch flip: *patch* is its change to the draft, *body* what the page
   *  stores for it right away. */
  onFlip: (patch: SlackCodeFlip, body: Partial<SlackConfigSave>) => void
  /** The PUT key of the switch whose flip was just stored: it shows "Saved.". */
  savedSwitch?: string | null
  readOnly: boolean
  /** The manifest the SAVED switches render (GET /api/slack/manifest). */
  manifestText: string | undefined
}) {
  // Where config.local.json lives, as the server names it (home shown as ~).
  const overlayPath = data.code_channel_dispatch_overlay_path || '~/.kiro/crew/config.local.json'
  const savedAt = (key: string) => savedSwitch === key && <SlackSwitchSaved />
  // Turning Agent sessions on only changes the manifest this page generates, so
  // the switch flips like any other. The permanent step is saving that manifest
  // in Slack, and the warning sits there, at the update steps.
  const setAgentSessions = (on: boolean) => {
    onFlip({ switches: { agent_sessions: on } }, { agent_sessions: on })
  }
  const setCodeChannels = (on: boolean) => {
    // A first enable turns helper agents on with it (the server does the same).
    const dispatch = on && data.code_channel_dispatch_on_enable === true ? true : draft.dispatch
    // Turning it on sends the helper value shown: the server would otherwise
    // decide helpers from the files as they are now, which a card read
    // earlier may not show, and an off shown here is then stored as an
    // explicit off. Not while config.local.json sets helper agents, or may:
    // the server refuses that write. The helper value is part of the flip
    // only when it is sent.
    const sendsDispatch = on && data.code_channel_dispatch_overlay !== true
    onFlip(
      { switches: { code_channels: on }, ...(sendsDispatch ? { dispatch } : {}) },
      { code_channels: on, ...(sendsDispatch ? { code_channel_dispatch: dispatch } : {}) },
    )
  }
  // The note says that Slack needs a change too, so it goes once Slack has it:
  // when the feature is live, or once a reading asks for no update. A granted
  // scope alone proves nothing (the older assistant view holds it too). Only a
  // reading the update panel below would also trust: it did not fail and was
  // taken for the saved switches. When unsure, the note stays.
  const statusQ = useSlackManifestStatus()
  const [recheckFailed] = useInstallRecheckFailed(statusQ.dataUpdatedAt)
  const savedKey = SLACK_CODE_SWITCHES.filter(f => !!data[f]).join(',')
  const reading = statusQ.data
  const readingCurrent = !!reading && !statusQ.isError && !recheckFailed
    && SLACK_CODE_SWITCHES.filter(f => reading.features?.includes(f)).join(',') === savedKey
  const installRead = readingCurrent ? reading.install ?? undefined : undefined
  // The update panel below lists steps for this reading.
  const updatePending = !!installRead && !NO_UPDATE_STEPS.has(installRead.status)
  const agentSessionsInSlack = data.agent_sessions && (
    !!data.agent_sessions_capability?.available
    || (!!installRead && NO_UPDATE_STEPS.has(installRead.status)))

  return (
    <SettingsSection title={i18nT('pages.settings.slackPanel.slackCode.section')}>
      <SettingsCard index={2}>
        {/* Framed, unlike the page's other borderless cards: it is the one
            section whose switches change the Slack app itself. */}
        <div className="rounded-lg border border-border p-4" data-testid="slack-code-section">
          {/* ── Switches, one row each, in registry order. The Agent sessions
              row (#21422) is the first, above Code channels. ── */}
          <div className="flex flex-col gap-4" data-testid="slack-code-switches">
            {/* ── Agent sessions ── */}
            <div>
              <SettingsToggle
                label={i18nT('pages.settings.slackPanel.slackCode.agent_sessions')}
                labelBadge={savedAt('agent_sessions')}
                checked={draft.switches.agent_sessions}
                onChange={setAgentSessions}
                disabled={readOnly}
                configKey="slack.agent_sessions"
              />
              {/* Muted: the switch is safe. The warn-toned warning is at the
                  manifest update steps, where the permanent step happens. Gone
                  once Slack has the setup. */}
              {!agentSessionsInSlack && (
                <div className="flex items-start gap-2 text-[12px] text-muted mt-1" data-testid="slack-agent-sessions-note">
                  <Info size={12} className="flex-none mt-0.5" />
                  {/* A new tab: this page may hold fields that are not saved yet. */}
                  <span>
                    <Trans
                      i18nKey="pages.settings.slackPanel.slackCode.agent_sessions_note"
                      components={{
                        // eslint-disable-next-line jsx-a11y/anchor-has-content, jsx-a11y/control-has-associated-label
                        guide: <a href={SLACK_CODE_GUIDE_URL} target="_blank" rel="noopener noreferrer" className="text-accent hover:underline" />,
                      }}
                    />
                  </span>
                </div>
              )}
              {data.agent_sessions && <CapabilityLine capability={data.agent_sessions_capability} updatePending={updatePending} />}
            </div>
            {/* ── Code channels ── */}
            <div>
              <SettingsToggle
                label={i18nT('pages.settings.slackPanel.slackCode.code_channels')}
                labelBadge={savedAt('code_channels')}
                description={i18nT('pages.settings.slackPanel.slackCode.code_channels_desc')}
                checked={draft.switches.code_channels}
                onChange={setCodeChannels}
                disabled={readOnly}
                configKey="slack.code_channels"
              />
              {/* A preview tag on a normal Slack setting. The description says
                  what on and off do, so the tag stands alone here. */}
              <div className="flex items-start gap-2 mt-1" data-testid="slack-code-preview-note">
                <Badge variant="aim" className="text-[11px] font-sans px-1.5 py-0 flex-none">{i18nT('pages.settings.slackPanel.slackCode.stage_tag')}</Badge>
              </div>
              {data.code_channels && <CapabilityLine capability={data.code_channels_capability} updatePending={updatePending} />}
              {/* ── Sub-toggle: on with a first enable of Code channels, then its own switch. ── */}
              {draft.switches.code_channels && (
                <div className="mt-3 ml-6 border-l border-border pl-4" data-testid="slack-code-dispatch">
                  <SettingsToggle
                    label={i18nT('pages.settings.slackPanel.slackCode.code_channel_dispatch')}
                    labelBadge={savedAt('code_channel_dispatch')}
                    description={i18nT('pages.settings.slackPanel.slackCode.code_channel_dispatch_desc')}
                    checked={draft.dispatch}
                    onChange={v => onFlip({ dispatch: v }, { code_channel_dispatch: v })}
                    disabled={readOnly || data.code_channel_dispatch_overlay === true}
                    configKey="slack.code_channel_dispatch"
                  />
                  {data.code_channel_dispatch_overlay === true && data.code_channel_dispatch_overlay_state === 'unreadable' && (
                    /* No hand-off: the card sits beside the Slack settings draft,
                       and the agent-chat navigation would discard what of it is
                       not saved. The toggle stays disabled until the file reads again. */
                    <div className="mt-1" data-testid="slack-code-dispatch-overlay" data-state="unreadable">
                      <ErrorNotice variant="inline" message={i18nT('pages.settings.slackPanel.slackCode.code_channel_dispatch_overlay_unreadable', { path: overlayPath })} />
                    </div>
                  )}
                  {data.code_channel_dispatch_overlay === true && data.code_channel_dispatch_overlay_state !== 'unreadable' && (
                    <div className="flex items-start gap-2 rounded-md border border-border bg-bg-elevated px-3 py-2 mt-1" data-testid="slack-code-dispatch-overlay" data-state="pinned">
                      <Info size={12} className="text-muted flex-none mt-0.5" />
                      <span className="text-[12px] text-muted">{data.code_channel_dispatch === true
                        ? i18nT('pages.settings.slackPanel.slackCode.code_channel_dispatch_overlay_on', { path: overlayPath })
                        : i18nT('pages.settings.slackPanel.slackCode.code_channel_dispatch_overlay_off', { path: overlayPath })}</span>
                    </div>
                  )}
                </div>
              )}
            </div>
            {/* ── Slack tools for your agents (Slack MCP). Manifest-only: the
                gateway runs nothing for it, so it has no capability line. Shown
                only when Connections offers the Slack card it is for, or when
                it is already on (so it can be turned off). ── */}
            {(data.slack_mcp_card || data.slack_mcp) && (
            <div>
              <SettingsToggle
                label={i18nT('pages.settings.slackPanel.slackCode.slack_mcp')}
                labelBadge={savedAt('slack_mcp')}
                description={i18nT('pages.settings.slackPanel.slackCode.slack_mcp_desc')}
                checked={draft.switches.slack_mcp}
                onChange={v => onFlip({ switches: { slack_mcp: v } }, { slack_mcp: v })}
                disabled={readOnly}
                configKey="slack.slack_mcp"
              />
              {/* What the app gains, in the manifest's own terms, for the reader
                  who wants it: the description above stays in plain words. */}
              {/* Normal text contrast, not muted: faint text on this row read as
                  a disabled control in the light theme. */}
              <details className="text-[12px] text-text mt-1" data-testid="slack-mcp-details">
                <summary className="cursor-pointer">{i18nT('pages.settings.slackPanel.slackCode.slack_mcp_details_title')}</summary>
                <p className="m-0 mt-1">{i18nT('pages.settings.slackPanel.slackCode.slack_mcp_details')}</p>
                {/* Why there is no Slack card; the guide to bring it back sits in
                    the no-card point in the box below, where the reader acts. */}
                {!data.slack_mcp_card && (
                  <p className="m-0 mt-1" data-testid="slack-mcp-details-no-card">
                    {i18nT('pages.settings.slackPanel.slackCode.slack_mcp_details_no_card')}
                  </p>
                )}
              </details>
              {/* No separate "safe to flip" note: the description above opens with
                  what flipping the switch does, before what agents can see. The
                  one-way PKCE step is named at the save step in the update panel
                  below, where it happens, never on the switch. */}
              {/* Only once the switch is on: that is when the manifest carries
                  these lines and saving it in Slack is the next step. No link
                  to Connections: this page may hold fields that are not saved
                  yet, and leaving the page would drop them. */}
              {draft.switches.slack_mcp && (
                <div className="flex items-start gap-2 rounded-md border border-warn/40 bg-warn/10 px-3 py-2 mt-2" data-testid="slack-mcp-before">
                  <AlertTriangle size={12} className="text-warn flex-none mt-0.5" aria-hidden />
                  <div className="flex flex-col gap-1 min-w-0 text-[12px] text-text">
                    <span className="font-semibold">{i18nT('pages.settings.slackPanel.slackCode.slack_mcp_before')}</span>
                    <ul className="m-0 pl-4 list-disc flex flex-col gap-0.5">
                      {/* No Slack card: the one point that decides the rest, first.
                          The fix is the link itself, inside the sentence, so a
                          translator can put it where the grammar needs it. */}
                      {!data.slack_mcp_card && (
                        <li data-testid="slack-mcp-no-card">
                          <Trans
                            i18nKey="pages.settings.slackPanel.slackCode.slack_mcp_no_card"
                            components={{
                              // eslint-disable-next-line jsx-a11y/anchor-has-content, jsx-a11y/control-has-associated-label
                              guide: <a href={CONNECTIONS_GUIDE_URL} target="_blank" rel="noopener noreferrer" className="underline" />,
                            }}
                          />
                        </li>
                      )}
                      <li>{i18nT('pages.settings.slackPanel.slackCode.slack_mcp_internal')}</li>
                      {data.slack_mcp_card && <li>{i18nT('pages.settings.slackPanel.slackCode.slack_mcp_connect')}</li>}
                      <li>{i18nT('pages.settings.slackPanel.slackCode.slack_mcp_expiry')}</li>
                    </ul>
                  </div>
                </div>
              )}
            </div>
            )}
          </div>

          {draft.switches.code_channels && (
            // Its own chunk: loaded only once the switch is on, so the Settings
            // page does not carry the defaults card for every visitor.
            <Suspense fallback={null}>
              <SlackCodeChannelDefaults data={data} draft={draft} saved={saved} onChange={onChange} readOnly={readOnly} />
            </Suspense>
          )}

          <SlackManifestUpdate data={data} manifestText={manifestText} />
        </div>
      </SettingsCard>
    </SettingsSection>
  )
}
