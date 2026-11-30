import { useState, useEffect, useCallback, useRef, type ComponentProps } from 'react'
import { useImeGuard } from '../../hooks/useImeGuard'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { ExternalLink, Check, AlertTriangle, Plus, X, Lock, RefreshCw, Info } from 'lucide-react'
import { SlackIcon } from '../../components/SlackIcon'
import { SettingsSection, SettingsCard, SettingsInput, SettingsToggle } from '../../components/settings'
import { SecretField } from '../../components/SecretField'
import { Input, Btn } from '../../components/ui'
import { api, type SlackConfigData, type SlackConfigSave } from '../../api/client'
import { ApiError } from '../../api/apiError'
import { copyToClipboard } from '../../utils/clipboard'

import { i18nT } from '../../i18n/t'
import { ChannelFolderBackfill } from './ChannelFolderBackfill'
import ErrorNotice from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'
import { SchemaRestartBadge } from '../../components/settingRef/RestartRequiredBadge'
import { SlackCodeSection, slackCodeDraftFrom, slackCodePayload, type SlackCodeDraft } from './SlackCodePanel'
import { useCrewMode } from '../../hooks/usePreviewFlag'
import { SLACK_CODE_SWITCHES } from './slackCodeSwitches'
import { forgetSlackInstallReading } from './SlackManifestUpdate'
import { lazyRetry } from '../../components/lazyRetry'
import { useConnectionsUiEnabled } from '../../hooks/useConnectionsUi'
import { connectionCardHref } from '../connections/connectionsLinks'
import type { SlackOwnerClaimProps } from './SlackOwnerClaim'
// Its own chunk, for the same budget reason as SlackSharedAccess below. A failed
// load shows an inline notice with Try again; the manual member-ID field beside
// it still works. No hand-off: this form holds unsaved fields.
const SlackOwnerClaim = lazyRetry<SlackOwnerClaimProps>(
  () => import('./SlackOwnerClaim').then(m => ({ default: m.SlackOwnerClaim })),
  {
    layout: 'inline',
    title: () => i18nT('pages.settings.slackOwnerClaim.load_failed'),
    scope: 'slack-owner-claim',
    askAgent: false,
  },
)
import type { SlackSetupWizard as SlackSetupWizardType } from './SlackSetupWizard'
// Its own chunk: only the Slack panel draws this section, and inside the Settings
// page chunk it put that chunk over its size budget. A failed load shows a notice
// with Try again in its place and leaves the rest of the form mounted. `inline`:
// one line whose raw chunk error is read out and shown on hover, never printed.
// No hand-off: the Slack settings form around this section holds unsaved fields.
const SlackSharedAccess = lazyRetry<object>(
  () => import('./SlackSharedAccess').then(m => ({ default: m.SlackSharedAccess })),
  {
    layout: 'inline',
    title: () => i18nT('pages.settings.slackSharedAccess.load_failed'),
    scope: 'slack-shared-access',
    askAgent: false,
  },
)
// Its own chunk too: a one-time setup flow. A failed load shows a notice with
// Try again in the wizard's place; the panel's own form stays below it.
// No hand-off: the Slack settings form below holds unsaved fields.
const SlackSetupWizard = lazyRetry<ComponentProps<typeof SlackSetupWizardType>>(
  () => import('./SlackSetupWizard').then(m => ({ default: m.SlackSetupWizard })),
  {
    layout: 'block',
    title: () => i18nT('pages.settings.slackWizard.load_failed'),
    scope: 'slack-setup-wizard',
    askAgent: false,
  },
)

/** Brand name — do-not-translate, so it lives here rather than in the catalog. */
const CHANNEL_NAME = "Slack"
const SETUP_GUIDE = 'https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/slack-setup.md'

type Draft = {
  owner_id: string
  command: string
  allowed_enterprise_ids: string[]
  /** `slack.tracking_channels` IDs; saved as adds and removes against the seed. */
  tracking_channels: string[]
  reactions_enabled: boolean
  show_thinking: boolean
  /** Whether Slack files its sessions in a folder at all (off = unfiled). */
  session_folder_on: boolean
  /** Folder name, kept while the toggle is off so turning it back on restores it. */
  session_folder: string
  /** Open a Slack thread in the owner's bot DM for every new dashboard session on its first message. */
  auto_link_sessions: boolean
  /** List conversations that start in Slack in the session list (off by default). */
  show_in_session_list: boolean
  /** Slack Code: the registered switches and the code-channel defaults. */
  code: SlackCodeDraft
}

function draftFrom(c: SlackConfigData): Draft {
  return {
    owner_id: c.owner_id,
    command: c.command,
    allowed_enterprise_ids: [...c.allowed_enterprise_ids],
    tracking_channels: [...(c.tracking_channels ?? [])],
    reactions_enabled: c.reactions_enabled,
    show_thinking: c.show_thinking,
    // A configured name IS the on-state — the backend has one field, where ""
    // means off, so the toggle is derived rather than separately persisted.
    session_folder_on: !!c.session_folder,
    session_folder: c.session_folder ?? '',
    auto_link_sessions: !!c.auto_link_sessions,
    // Only a real `true` reads as on: absent is off, the gateway's own default.
    show_in_session_list: c.show_in_session_list === true,
    code: slackCodeDraftFrom(c),
  }
}

/** Status pill mirroring the connection state of the messaging gateway. */
function StatusBadge({ config }: { config: SlackConfigData }) {
  const [dot, text, cls] = config.connected
    ? ['var(--ok)', i18nT('pages.settings.slackPanel.connected'), 'text-ok']
    : config.configured
      ? ['var(--warn)', i18nT('pages.settings.slackPanel.not_connected'), 'text-warn']
      : ['var(--muted)', i18nT('pages.settings.slackPanel.needs_setup'), 'text-muted']
  return (
    <span className={`inline-flex items-center gap-1.5 text-[12px] font-medium ${cls}`}>
      <span className="w-1.5 h-1.5 rounded-full" style={{ background: dot }} />
      {text}
    </span>
  )
}

/**
 * The sentence for a recorded connect failure. One mapper for the startup
 * reading and a Reconnect click, so the same failure reads the same way
 * whichever attempt produced it.
 */
function describeConnectError(code: string): string {
  switch (code) {
    case 'invalid_auth': return i18nT('pages.settings.slackPanel.connect_error_invalid_auth')
    case 'tokens_missing': return i18nT('pages.settings.slackPanel.connect_error_tokens_missing')
    case 'owner_id_missing': return i18nT('pages.settings.slackPanel.connect_error_owner_id_missing')
    case 'enterprise_validation_failed': return i18nT('pages.settings.slackPanel.connect_error_enterprise_validation_failed')
    case 'denied_by_policy': return i18nT('pages.settings.slackPanel.connect_error_denied_by_policy')
    case 'workspace_switch_needs_restart': return i18nT('pages.settings.slackPanel.connect_error_workspace_switch_needs_restart')
    case 'owner_change_needs_restart': return i18nT('pages.settings.slackPanel.connect_error_owner_change_needs_restart')
    default: return i18nT('pages.settings.slackPanel.connect_error_other', { error: code })
  }
}

/**
 * The gateway's recorded connect failure (`connect_error`), kept apart from
 * {@link connectionHint}: it is the outcome of something that FAILED, so it
 * renders through `ErrorNotice`, while the hint describes a state that has not
 * gone wrong yet.
 */
function connectError(config: SlackConfigData): string {
  if (config.connected || !config.configured || !config.connect_error) return ''
  return describeConnectError(config.connect_error)
}

/** One-line explanation of WHY Slack is not connected, with the fix. */
function connectionHint(config: SlackConfigData): string {
  if (config.connected) return ''
  // Both tokens without an owner still reads "Needs setup"; name the missing piece.
  if (config.bot_token_set && config.app_token_set && !config.owner_id) {
    return i18nT('pages.settings.slackPanel.owner_id_missing')
  }
  // A recorded failure is shown by `connectError`; "saved but not yet active"
  // would only repeat it underneath.
  if (!config.configured || config.connect_error) return ''
  return i18nT('pages.settings.slackPanel.tokens_saved_click_reconnect')
}

/**
 * Why a Reconnect click got no handshake result. A refusal the gateway answered
 * carries its own `code`; anything else (no answer, an unstructured body from a
 * proxy) means the request never reached a gateway that could answer it.
 */
function reconnectRefusal(e: unknown): string {
  let code = ''
  if (e instanceof ApiError) {
    try {
      const body: unknown = JSON.parse(e.body)
      if (body && typeof body === 'object' && typeof (body as { code?: unknown }).code === 'string') {
        code = (body as { code: string }).code
      }
    } catch {
      code = ''
    }
  }
  switch (code) {
    case 'remote_read_only': return i18nT('pages.settings.slackPanel.slack_settings_are_managed_on_the_machine_runnin')
    case 'slack_reconnect_unavailable': return i18nT('pages.settings.slackPanel.reconnect_unavailable')
    case 'credential_store_unreadable': return i18nT('pages.settings.slackPanel.reconnect_credentials_unreadable')
    default: return i18nT('pages.settings.slackPanel.reconnect_failed_is_the_gateway_running')
  }
}

type ReconnectOutcome = { connected: true } | { connected: false; message: string }

/** Editor for a list of plain string IDs (channels, enterprise orgs, user IDs, emails). */
export function TagListEditor({ label, description, hint, values, placeholder, onChange, validate, readOnly, onPendingChange }: {
  label: string
  description?: string
  /** An info tip beside the label, for prose that explains what the list IS;
   *  the same split as the Settings row primitives' `hint`. */
  hint?: string
  values: string[]
  placeholder: string
  onChange: (next: string[]) => void
  validate?: (v: string) => boolean
  readOnly?: boolean
  /** Told when the add box gains typed-but-not-added text (true) and when it
   *  loses it again (false), by clearing, by Add, or by this editor unmounting.
   *  That text lives only here, so a parent that guards unsaved edits needs it. */
  onPendingChange?: (hasPending: boolean) => void
}) {
  const [draft, setDraft] = useState('')
  const [err, setErr] = useState('')
  const hasPending = !!draft.trim()
  const pendingCb = useRef(onPendingChange)
  useEffect(() => { pendingCb.current = onPendingChange }, [onPendingChange])
  const reportedPending = useRef(false)
  useEffect(() => {
    if (reportedPending.current === hasPending) return
    reportedPending.current = hasPending
    pendingCb.current?.(hasPending)
  }, [hasPending])
  useEffect(() => () => {
    if (reportedPending.current) pendingCb.current?.(false)
  }, [])
  const ime = useImeGuard()
  const add = () => {
    const v = draft.trim()
    if (!v) return
    if (validate && !validate(v)) { setErr(i18nT('pages.settings.slackPanel.not_a_valid_id', { name: v })); return }
    if (values.includes(v)) { setDraft(''); return }
    onChange([...values, v])
    setDraft('')
    setErr('')
  }
  return (
    <div data-setting-label={label} className="flex flex-col gap-1.5 py-1.5">
      <div className="flex items-center gap-1.5">
        <span className="text-[13px] font-semibold text-text">{label}</span>
        {hint && <InfoTip text={hint} placement="top" />}
      </div>
      {description && <div className="text-[12px] text-muted">{description}</div>}
      {values.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {values.map(v => (
            <span key={v} className="inline-flex max-w-full items-center gap-1 rounded-md border border-border bg-bg-elevated px-2 py-1 text-[12px] font-mono text-text">
              {/* break-all, not truncate: these ids are opaque and a user checking
                  one against their console needs every character. A Webex space id
                  is a single unbreakable base64 token, so without this it runs off
                  the card at narrow widths. */}
              <span className="min-w-0 break-all">{v}</span>
              {!readOnly && (
                <button type="button" onClick={() => onChange(values.filter(x => x !== v))}
                  className="shrink-0 text-muted hover:text-danger transition-colors" aria-label={i18nT('pages.settings.slackPanel.remove', { name: v })}>
                  <X size={12} />
                </button>
              )}
            </span>
          ))}
        </div>
      )}
      {values.length === 0 && readOnly && <div className="text-[12px] text-muted">{i18nT('pages.settings.slackPanel.none')}</div>}
      {!readOnly && (
        <div className="flex items-center gap-2">
          {/* min-w-0 + flex-1: a `flex-none` input keeps its intrinsic width, which
              pushes the Add button off the card at 320px. Letting the input shrink
              keeps both on one row at every width the repo supports. */}
          <Input value={draft} placeholder={placeholder} aria-label={label} className="min-w-0 flex-1 font-mono"
            onChange={e => { setDraft(e.target.value); setErr('') }}
            {...ime.bindEnter({ onEnter: add })} />
          <Btn onClick={add} disabled={!draft.trim()} className="shrink-0"><Plus size={13} /> {i18nT('pages.settings.slackPanel.add')}</Btn>
        </div>
      )}
      {/* Client-side validation only ("X is not a valid ID") — there is nothing
          for the agent to diagnose, so no hand-off. */}
      <ErrorNotice message={err} variant="inline" />
    </div>
  )
}

/** Slack channel-integration settings. */
export function SlackPanel() {
  const qc = useQueryClient()
  const { data, isLoading, isError } = useQuery<SlackConfigData>({
    queryKey: ['slack-config'],
    queryFn: api.getSlackConfig,
    retry: false,
    // An ambient focus refetch mid-edit would hand back a fresh `data`
    // object and clobber unsaved edits via the sync effect below.
    refetchOnWindowFocus: false,
  })
  // The Slack card under Settings → Connections exists only while that gallery is on.
  const connectionsUi = useConnectionsUiEnabled()
  const conductorModeOffered = useCrewMode()

  const [draft, setDraft] = useState<Draft | null>(null)
  const [botToken, setBotToken] = useState('')
  const [appToken, setAppToken] = useState('')
  const [botClear, setBotClear] = useState(false)
  const [appClear, setAppClear] = useState(false)
  // Bump to remount that secret field after a save.
  const [botKey, setBotKey] = useState(0)
  const [appKey, setAppKey] = useState(0)
  // The save's onSuccess reads the token fields as they are when it lands,
  // not as they were when the request started.
  const secretsRef = useRef({ botToken, appToken })
  useEffect(() => { secretsRef.current = { botToken, appToken } }, [botToken, appToken])
  const [saved, setSaved] = useState(false)
  const [restartHint, setRestartHint] = useState(false)
  // Sticky until a reconnect succeeds: a later config-only save must not hide
  // that earlier saved credentials are still not live.
  const [reconnectHint, setReconnectHint] = useState(false)
  // Counts saves that asked for a reconnect. A reconnect clears the hint only
  // when no such save landed after it started: that save's credentials may
  // not be the ones the reconnect read.
  const credSaves = useRef(0)
  const [reconnectOutcome, setReconnectOutcome] = useState<ReconnectOutcome | null>(null)
  const [verifyWarning, setVerifyWarning] = useState('')
  const [tokensVerified, setTokensVerified] = useState(false)
  const [manifestCopied, setManifestCopied] = useState(false)
  // Separate from `!manifestCopied`: idle and failed both read as not-copied,
  // but only the failure needs a notice (same split as MobileLoginCard).
  const [manifestCopyFailed, setManifestCopyFailed] = useState(false)

  // Public manifest template + one-click Slack create URL (no secrets).
  const manifestQ = useQuery({
    queryKey: ['slack-manifest'],
    queryFn: () => api.getSlackManifest(),
    staleTime: Infinity,
    retry: false,
  })
  // The update panel copies this YAML to reinstall the app, so it gets it only
  // while it is the one for the SAVED switches: not during the refetch a save
  // starts, not after that refetch failed (React Query keeps the old data),
  // and not when the switches it was rendered for differ from the saved ones.
  const savedSwitches = SLACK_CODE_SWITCHES.filter(k => !!data?.[k]).sort().join(',')
  const manifestFeatures = manifestQ.data?.features
  const manifestMatchesSaved = manifestQ.isSuccess && !manifestQ.isFetching && !manifestQ.isError
    && (manifestFeatures === undefined || [...manifestFeatures].sort().join(',') === savedSwitches)
  // Every way out of this page (Copy, Create, the update panel) exports only this.
  const currentManifest = manifestMatchesSaved ? manifestQ.data : undefined

  const copyManifest = useCallback(async () => {
    if (!currentManifest) return
    setManifestCopyFailed(false)
    // The shared helper, not `navigator.clipboard.writeText` directly: on a
    // plain-HTTP remote dashboard `navigator.clipboard` is undefined, and a
    // direct call throws synchronously before any `.catch()` could attach — so
    // the copy failed AND nothing reported it. The helper guards the API, falls
    // back to `execCommand`, and resolves `false` (or rejects) when both fail.
    let ok = false
    try {
      ok = await copyToClipboard(currentManifest.manifest)
    } catch {
      ok = false
    }
    if (!ok) {
      setManifestCopyFailed(true)
      return
    }
    setManifestCopied(true)
    setTimeout(() => setManifestCopied(false), 1500)
  }, [currentManifest])
  const [error, setError] = useState('')
  // Opt-in: only the "Setup wizard" button opens it, so with it closed the
  // panel is exactly the default setup path it was. Once open it stays open
  // through the last step (which comes after the connection) until Close.
  const [wizardOpen, setWizardOpen] = useState(false)

  // Sync the local draft when server config first arrives. Only the initial
  // load seeds it: a background refetch or a save's invalidation must not
  // discard in-progress edits (including a just-pasted token).
  const syncArmed = useRef(true)
  // What the Slack Code draft was seeded from on load, then what each save
  // sent. The save sends only the fields that differ from THIS snapshot, not
  // from the latest refetch: a background refetch that picks up a CLI edit
  // leaves the draft as it was, so comparing against the refreshed data would
  // send the stale draft value and undo it.
  const codeBaseline = useRef<SlackCodeDraft | null>(null)
  // The owner ID the draft was seeded from (then the one a save sent), for the
  // same reason: the save sends the owner only when the field was edited, so a
  // save that lands while "Claim in Slack" confirms cannot write the old value back.
  const ownerBaseline = useRef('')
  // The tracked channels the draft was seeded from, then the list each save
  // sent: the save sends only what was added and removed here, so a channel
  // added in Slack (/kirocrew channels) since this page loaded is not removed
  // by a save of the older list.
  const trackingBaseline = useRef<string[]>([])
  useEffect(() => {
    if (data && syncArmed.current) {
      syncArmed.current = false
      const seeded = draftFrom(data)
      codeBaseline.current = seeded.code
      ownerBaseline.current = seeded.owner_id.trim()
      trackingBaseline.current = seeded.tracking_channels
      setDraft(seeded)
      setBotToken(''); setAppToken(''); setBotClear(false); setAppClear(false)
    }
  }, [data])

  const saveMut = useMutation({
    mutationFn: ({ body }: { body: Partial<SlackConfigSave>; code: SlackCodeDraft; tracking: string[] }) => api.saveSlackConfig(body),
    onError: (e: unknown) => {
      // The API client throws with the raw response body; extract the
      // server's error field (e.g. "bot_token rejected by Slack
      // (invalid_auth)") for clean display.
      let msg = i18nT('pages.settings.slackPanel.save_failed_is_the_gateway_running')
      if (e instanceof Error && e.message) {
        try {
          msg = JSON.parse(e.message).error ?? e.message
        } catch {
          msg = e.message
        }
      }
      // Persist until the next save attempt clears it: the rejected draft is
      // still in the form, and a notice that erases itself after a few seconds
      // leaves a quiet form that reads as saved.
      setError(msg)
    },
    onSuccess: (res, { body: vars, code, tracking }) => {
      setSaved(true)
      setRestartHint(!!res.restart_required)
      if (res.reconnect_required) {
        credSaves.current += 1
        setReconnectHint(true)
        // The last click's outcome described the credentials before this save.
        setReconnectOutcome(null)
      } else if (res.restart_required) {
        // A restart applies every saved credential, and an owner change makes
        // Reconnect refuse: an earlier save's Reconnect offer is retired.
        setReconnectHint(false)
      }
      setVerifyWarning(res.verify_warning || '')
      setTokensVerified(!!(vars.bot_token || vars.app_token) && !res.verify_warning)
      codeBaseline.current = code
      trackingBaseline.current = tracking
      if (vars.owner_id !== undefined) ownerBaseline.current = vars.owner_id
      // Not re-arming the draft sync: the server took the values we sent, and
      // a reseed would overwrite any field edited while the save was in
      // flight. Only the tokens just sent are cleared, and only while the
      // field still holds what was sent.
      const s = secretsRef.current
      const nextBot = vars.bot_token && s.botToken.trim() === vars.bot_token ? '' : s.botToken
      const nextApp = vars.app_token && s.appToken.trim() === vars.app_token ? '' : s.appToken
      setBotToken(nextBot)
      setAppToken(nextApp)
      if (vars.bot_token_clear) setBotClear(false)
      if (vars.app_token_clear) setAppClear(false)
      // Collapse each token field to its stored preview unless it holds a token
      // typed since; a pending removal survives (`cleared` is held here).
      if (!nextBot) setBotKey(k => k + 1)
      if (!nextApp) setAppKey(k => k + 1)
      // A blank folder name was saved as the channel's own name: show that,
      // unless the field was cleared after a named folder was sent.
      setDraft(d => (d && d.session_folder_on && !d.session_folder.trim() && vars.session_folder === CHANNEL_NAME
        ? { ...d, session_folder: vars.session_folder }
        : d))
      setTimeout(() => setSaved(false), 6000)
      qc.invalidateQueries({ queryKey: ['slack-config'] })
      // The manifest renders for the saved Slack Code switches, so a save can
      // change it and what the installed app is compared against.
      qc.invalidateQueries({ queryKey: ['slack-manifest'] })
      // The status read records the install's scopes; the capability lines come
      // from the config query, so read it once more after the status settles.
      // A new or cleared bot token may be another app: start its reading over
      // instead of keeping the previous app's while the new one loads.
      const tokenChanged = !!(vars.bot_token || vars.bot_token_clear)
      void (tokenChanged
        ? forgetSlackInstallReading(qc)
        : qc.invalidateQueries({ queryKey: ['slack-manifest-status'] }))
        .then(() => qc.invalidateQueries({ queryKey: ['slack-config'] }))
    },
  })

  const reconnectMut = useMutation({
    mutationFn: () => api.reconnectSlack(),
    // The previous outcome steps aside while the click is in flight, so
    // "Reconnecting…" never sits beside a red "failed" from the last try.
    onMutate: () => {
      setReconnectOutcome(null)
      return { credSavesAtStart: credSaves.current }
    },
    onSuccess: (res, _vars, ctx) => {
      // A refusal leaves a working connection up, so `connected` can be true
      // beside a `connect_error`: the error is this click's outcome.
      if (res.connected && !res.connect_error) {
        setReconnectOutcome({ connected: true })
        if (ctx?.credSavesAtStart === credSaves.current) setReconnectHint(false)
      } else {
        setReconnectOutcome({
          connected: false,
          message: i18nT('pages.settings.slackPanel.reconnect_failed', { reason: describeConnectError(res.connect_error) }),
        })
      }
      qc.invalidateQueries({ queryKey: ['slack-config'] })
    },
    onError: (e: unknown) => setReconnectOutcome({ connected: false, message: reconnectRefusal(e) }),
  })

  const handleSave = useCallback(() => {
    if (!draft) return
    setError('')
    const owner = draft.owner_id.trim()
    const trackAdd = draft.tracking_channels.filter(c => !trackingBaseline.current.includes(c))
    const trackRemove = trackingBaseline.current.filter(c => !draft.tracking_channels.includes(c))
    const base = codeBaseline.current ?? draft.code
    // config.local.json sets "Always use conductor mode", or may: never send it.
    const conductorLocked = (data?.conductor_mode_overlay_state ?? 'absent') !== 'absent'
    // The same for helper agents, read from the latest config like the card's lock.
    const dispatchLocked = data?.code_channel_dispatch_overlay === true
    const payload: Partial<SlackConfigSave> = {
      ...(owner !== ownerBaseline.current ? { owner_id: owner } : {}),
      command: draft.command.trim(),
      allowed_enterprise_ids: draft.allowed_enterprise_ids,
      ...(trackAdd.length ? { tracking_channels_add: trackAdd } : {}),
      ...(trackRemove.length ? { tracking_channels_remove: trackRemove } : {}),
      reactions_enabled: draft.reactions_enabled,
      show_thinking: draft.show_thinking,
      // Off sends "" (the field's off-state); on with a blank name falls back
      // to "Slack", which is what the toggle's description promises.
      session_folder: draft.session_folder_on ? (draft.session_folder.trim() || CHANNEL_NAME) : '',
      auto_link_sessions: draft.auto_link_sessions,
      show_in_session_list: draft.show_in_session_list,
      ...slackCodePayload(draft.code, base, conductorLocked, dispatchLocked),
    }
    if (botClear) payload.bot_token_clear = true
    else if (botToken.trim()) payload.bot_token = botToken.trim()
    if (appClear) payload.app_token_clear = true
    else if (appToken.trim()) payload.app_token = appToken.trim()
    // What the save stores: a locked switch the payload leaves out keeps its saved value.
    const code = {
      ...draft.code,
      conductorMode: conductorLocked ? base.conductorMode : draft.code.conductorMode,
      conductorCodeOnly: conductorLocked ? base.conductorCodeOnly : draft.code.conductorCodeOnly,
      dispatch: dispatchLocked ? base.dispatch : draft.code.dispatch,
    }
    saveMut.mutate({ body: payload, code, tracking: draft.tracking_channels })
  }, [draft, botToken, appToken, botClear, appClear, saveMut, data?.conductor_mode_overlay_state, data?.code_channel_dispatch_overlay])

  if (isLoading) return <p className="text-[13px] text-muted p-4">{i18nT('pages.settings.slackPanel.loading_slack_config')}</p>
  // Nothing to lose here: the form is not mounted in this branch.
  if (isError || !data || !draft) return <ErrorNotice className="m-4" message={i18nT('pages.settings.slackPanel.cannot_load_slack_config_is_the_gateway_running')} askAgent />

  const upd = (patch: Partial<Draft>) => setDraft(d => (d ? { ...d, ...patch } : d))
  // `config.local.json` sets "Always use conductor mode", or may: a save here could
  // not change it. Pinned: the server's (overlay-applied) value, never a draft kept
  // from before the pin; unreadable: off, as every reader of the switch takes it.
  const conductorOverlay = data.conductor_mode_overlay_state ?? 'absent'
  const conductorValue = conductorOverlay === 'pinned'
    ? data.conductor_mode === true
    : conductorOverlay === 'unreadable' ? false : draft.code.conductorMode
  // On through the earlier code-channel key only: covers new code channels, not threads.
  const conductorCodeOnly = conductorOverlay === 'absent' && draft.code.conductorMode && draft.code.conductorCodeOnly
  // Where config.local.json lives, as the server names it (home shown as ~).
  const overlayPath = data.code_channel_dispatch_overlay_path || '~/.kiro/crew/config.local.json'
  const showWizard = wizardOpen
  const ro = data.read_only
  // A click's own outcome (or one in flight) replaces the recorded reading:
  // both describe the same connection, and two notices read as two problems.
  const showRecorded = !reconnectMut.isPending && reconnectOutcome === null
  const startupError = showRecorded ? connectError(data) : ''
  const hint = showRecorded ? connectionHint(data) : ''
  const reconnectBtn = (testId: string) => (
    <Btn data-testid={testId} className="shrink-0" onClick={() => reconnectMut.mutate()} disabled={reconnectMut.isPending}>
      <RefreshCw size={13} />
      {reconnectMut.isPending ? i18nT('pages.settings.slackPanel.reconnecting') : i18nT('pages.settings.slackPanel.reconnect')}
    </Btn>
  )

  return (
    // Placeholders here are sample IDs (U0123ABC456, E0123ABC456) that look
    // like real values. The app-wide placeholder colour is --muted, the
    // secondary-text token, which in light themes sits close to typed text, so
    // a sample read as a saved ID. 75% of --muted keeps 3:1 on the field in
    // every built-in palette (SlackPanel.placeholderTone.test.ts) and is clearly
    // lighter than typed text. `contents` keeps the layout identical.
    <div className="contents [&_:is(input,textarea)::placeholder]:text-muted/75">
      {/* ── Header ── */}
      <div className="flex items-start gap-3 mb-1 mt-1">
        <div className="w-9 h-9 rounded-lg bg-bg-elevated border border-border flex items-center justify-center flex-none">
          <SlackIcon size={20} />
        </div>
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-3 flex-wrap">
            <h3 className="text-[15px] font-semibold text-text-strong">{i18nT('pages.settings.slackPanel.slack')}</h3>
            <StatusBadge config={data} />
            {/* Hidden on read-only remote sessions, like Save: the route is local-only. */}
            {!ro && reconnectBtn('slack-reconnect')}
            {/* Local only too: every step of the wizard saves or reconnects. */}
            {!ro && !showWizard && (
              <Btn data-testid="slack-wizard-open" className="shrink-0" onClick={() => setWizardOpen(true)}>
                {i18nT('pages.settings.slackWizard.title')}
              </Btn>
            )}
          </div>
          <p className="text-[12px] text-muted mt-1">
            {i18nT('pages.settings.slackPanel.talk_to_your_agents_from_slack_over_socket_mode')}
          </p>
          {/* Slack's MCP tools are a separate sign-in from this bot, made on the
              Slack card under Settings → Connections. A new tab, so this form and
              its unsaved fields stay put; the tab shares this session's cookie. */}
          {connectionsUi && (
            <p className="text-[12px] text-muted mt-1">
              {i18nT('pages.settings.slackPanel.slack_tools_hint')}{' '}
              <a
                data-testid="slack-connections-link"
                href={connectionCardHref('slack')}
                target="_blank" rel="noopener noreferrer"
                className="inline-flex items-center gap-1 font-medium text-accent hover:underline"
              >
                {i18nT('pages.settings.slackPanel.slack_tools_link')} <ExternalLink size={12} />
              </a>
            </p>
          )}
          {/* No hand-off: `botToken` / `appToken` (SecretField drafts, never
              persisted) and the unsaved `draft` (owner id, enterprise allow-list,
              command, session folder) live in this panel's local state —
              navigating to the chat would discard them. */}
          <ErrorNotice message={startupError} className="mt-2" />
          {reconnectOutcome?.connected && (
            <p className="text-[12px] text-ok mt-1 flex items-center gap-1.5">
              <Check size={12} className="flex-none" />
              {i18nT('pages.settings.slackPanel.reconnect_succeeded')}
            </p>
          )}
          {/* No hand-off: the same unsaved `botToken` / `appToken` / `draft` as above. */}
          <ErrorNotice message={reconnectOutcome && !reconnectOutcome.connected ? reconnectOutcome.message : ''} className="mt-2" />
          {hint && (
            <p className="text-[12px] text-warn mt-1 flex items-center gap-1.5">
              <AlertTriangle size={12} className="flex-none" />
              {hint}
            </p>
          )}
        </div>
      </div>

      {/* ── Read-only notice (remote session) ── */}
      {ro && (
        <div className="flex items-center gap-2 rounded-md border border-border bg-bg-elevated px-3 py-2 mb-3">
          <Lock size={13} className="text-muted flex-none" />
          <span className="text-[12px] text-muted">
            {i18nT('pages.settings.slackPanel.slack_settings_are_managed_on_the_machine_runnin')}
          </span>
        </div>
      )}

      {/* ── Setup wizard: the same writes as the form below, one step per screen ── */}
      {showWizard && (
        <SlackSetupWizard
          data={data}
          describeConnectError={describeConnectError}
          orgGuideUrl={manifestQ.data?.org_guide_url}
          // The wizard stores tokens itself and reports the plain fields it
          // saved: the form takes only those, so a later form save cannot send
          // a stale owner or command back, and unsaved edits elsewhere stay.
          onSaved={saved => {
            if (saved.owner_id !== undefined) ownerBaseline.current = saved.owner_id
            setDraft(d => (d ? { ...d, ...saved } : d))
          }}
          renderOwnerClaim={onClaimed => (
            <SlackOwnerClaim config={data} onOwnerChange={id => {
              ownerBaseline.current = id
              upd({ owner_id: id })
              onClaimed(id)
            }} />
          )}
          onClose={() => setWizardOpen(false)}
        />
      )}

      {/* ── Credentials guide ── always shown (Copy manifest YAML and the setup
          guide stay reachable); only its Create link steps aside while the
          wizard is open, since two Create buttons would make a second app. */}
      <SettingsSection title={i18nT('pages.settings.slackPanel.get_your_credentials')}>
        <SettingsCard>
          <p className="text-[13px] text-text m-0">
            {/* While the wizard is open it is the one Create step, named after the
                user's alias; this card must not name a different app. */}
            {showWizard
              ? i18nT('pages.settings.slackWizard.card_while_open')
              : i18nT('pages.settings.slackPanel.create_the_slack_app_from_the_manifest', { alias: manifestQ.data?.alias ?? 'you' })}
          </p>
          <div className="flex items-center gap-2 mt-2 flex-wrap">
            {!showWizard && (
              <a
                href={currentManifest?.create_url ?? '#'}
                tabIndex={currentManifest ? undefined : -1}
                target="_blank" rel="noopener noreferrer"
                aria-disabled={!currentManifest}
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-[13px] font-medium border transition-all ${currentManifest ? 'bg-accent text-accent-fg border-accent hover:bg-accent-hover' : 'border-border text-muted pointer-events-none'}`}
              >
                {i18nT('pages.settings.slackPanel.create_slack_app')} <ExternalLink size={13} />
              </a>
            )}
            <Btn onClick={() => { void copyManifest() }} disabled={!currentManifest}>
              {manifestCopied ? <><Check size={13} /> {i18nT('pages.settings.slackPanel.copied')}</> : i18nT('pages.settings.slackPanel.copy_manifest_yaml')}
            </Btn>
            <a href={SETUP_GUIDE} target="_blank" rel="noopener noreferrer"
              className="inline-flex items-center gap-1.5 text-[13px] font-medium text-accent hover:underline">
              {i18nT('pages.settings.slackPanel.setup_guide')} <ExternalLink size={13} />
            </a>
          </div>
          {/* No hand-off for either: the token fields and the unsaved `draft`
              share this panel, and navigating to the chat would discard them. The
              setup-guide link beside them is the recovery path. */}
          {manifestQ.isError && (
            <ErrorNotice variant="inline" className="mt-2" message={i18nT('pages.settings.slackPanel.manifest_unavailable')} />
          )}
          {manifestCopyFailed && (
            <ErrorNotice variant="inline" className="mt-2" message={i18nT('pages.settings.slackPanel.copy_manifest_failed')} onDismiss={() => setManifestCopyFailed(false)} />
          )}
        </SettingsCard>
      </SettingsSection>

      {/* ── Required tokens ── */}
      <SettingsSection title={i18nT('pages.settings.slackPanel.required')}>
        <SettingsCard index={1}>
          <SecretField
            key={`bot-${botKey}`}
            label={i18nT('pages.settings.slackPanel.slack_bot_token')}
            description={i18nT('pages.settings.slackPanel.from_oauth_permissions_after_installing_your_sla')}
            placeholder={i18nT('pages.settings.slackPanel.paste_slack_bot_token_xoxb')}
            isSet={data.bot_token_set}
            preview={data.bot_token_preview}
            readOnly={ro}
            // A value still pending (typed during a save) stays in the editor,
            // even once the refetch reports a stored credential.
            editing={botToken ? true : undefined}
            value={botToken}
            onChange={setBotToken}
            cleared={botClear}
            onClearedChange={setBotClear}
            setupLink={{ href: SETUP_GUIDE, label: i18nT('pages.settings.slackPanel.where_to_find_the_bot_token') }}
          />
          <SecretField
            key={`app-${appKey}`}
            label={i18nT('pages.settings.slackPanel.slack_app_token')}
            description={i18nT('pages.settings.slackPanel.app_level_token_required_for_socket_mode_starts')}
            placeholder={i18nT('pages.settings.slackPanel.paste_slack_app_token_xapp')}
            isSet={data.app_token_set}
            preview={data.app_token_preview}
            readOnly={ro}
            // A value still pending (typed during a save) stays in the editor,
            // even once the refetch reports a stored credential.
            editing={appToken ? true : undefined}
            value={appToken}
            onChange={setAppToken}
            cleared={appClear}
            onClearedChange={setAppClear}
            setupLink={{ href: SETUP_GUIDE, label: i18nT('pages.settings.slackPanel.where_to_find_the_app_token') }}
          />
        </SettingsCard>
      </SettingsSection>

      {/* ── Slack Code: switches, code-channel defaults, manifest update ──
          Right below the tokens, above the rest of the configuration: turning
          a switch on is followed by updating the Slack app, and both happen
          in this one card, with the page's own save inside it. */}
      <SlackCodeSection
        data={data}
        draft={draft.code}
        onChange={patch => setDraft(d => (d ? { ...d, code: { ...d.code, ...patch } } : d))}
        readOnly={ro}
        manifestText={currentManifest?.manifest}
        onSave={handleSave}
        saving={saveMut.isPending}
      />

      {/* ── Identity & access ── */}
      <SettingsSection title={i18nT('pages.settings.slackPanel.identity_access')}>
        <SettingsCard index={3}>
          <SlackOwnerClaim config={data} onOwnerChange={id => { ownerBaseline.current = id; upd({ owner_id: id }) }} />
          <SettingsInput
            label={i18nT('pages.settings.slackPanel.owner_slack_member_id')}
            description={i18nT('pages.settings.slackPanel.the_one_member_who_can_always_interact_with_the')}
            value={draft.owner_id}
            onChange={v => upd({ owner_id: v })}
            placeholder={i18nT('pages.settings.slackPanel.u0123abc456')}
            disabled={ro}
          />
          <TagListEditor
            label={i18nT('pages.settings.slackPanel.allowed_enterprise_orgs')}
            description={i18nT('pages.settings.slackPanel.enterprise_grid_org_ids_to_allow_starts_with_e_o_summary')} hint={i18nT('pages.settings.slackPanel.enterprise_grid_org_ids_to_allow_starts_with_e_o')}
            values={draft.allowed_enterprise_ids}
            placeholder={i18nT('pages.settings.slackPanel.e0123abc456')}
            onChange={v => upd({ allowed_enterprise_ids: v })}
            validate={v => /^[ET][A-Z0-9]+$/.test(v)}
            readOnly={ro}
          />
          {/* Where the agent may post, react, pin and read. The refusal for an
              untracked channel names this row (slack/tracked_channels.py), so
              keep the label and that text together. */}
          <TagListEditor
            label={i18nT('pages.settings.slackPanel.tracked_channels')}
            description={i18nT('pages.settings.slackPanel.tracked_channels_summary')}
            hint={i18nT('pages.settings.slackPanel.tracked_channels_hint')}
            values={draft.tracking_channels}
            placeholder={i18nT('pages.settings.slackPanel.c0123abc456')}
            onChange={v => upd({ tracking_channels: v })}
            validate={v => /^[CG][A-Z0-9]{2,}$/.test(v)}
            readOnly={ro}
          />
          {/* Off by default: lets the people listed here drive this Crew as the
              owner. Applies on its own, outside the Save below. Its own row of the
              card, so a failed load's one-line notice sits in a padded row; hidden
              while the section renders nothing. */}
          <div className="empty:hidden"><SlackSharedAccess /></div>
        </SettingsCard>
      </SettingsSection>

      {/* ── Behavior ── */}
      <SettingsSection title={i18nT('pages.settings.slackPanel.behavior')}>
        <SettingsCard index={4}>
          <SettingsInput
            label={i18nT('pages.settings.slackPanel.slash_command')}
            description={i18nT('pages.settings.slackPanel.trigger_word_for_the_slack_slash_command_without')}
            value={draft.command}
            onChange={v => upd({ command: v })}
            placeholder={i18nT('pages.settings.slackPanel.kirocrew')}
            disabled={ro}
          />
          {/* The one slack.* field that cannot hot-apply: the slash command is
              registered in the Slack app manifest. The badge answers from the
              schema, so it disappears by itself if that ever changes. */}
          <div className="-mt-1 pb-1"><SchemaRestartBadge configKey="slack.command" /></div>
          <SettingsToggle
            label={i18nT('pages.settings.slackPanel.phase_reactions')}
            hint={i18nT('pages.settings.slackPanel.show_phase_aware_emoji_reactions_queued_thinking')}
            checked={draft.reactions_enabled}
            onChange={v => upd({ reactions_enabled: v })}
            disabled={ro}
          />
          <SettingsToggle
            label={i18nT('pages.settings.slackPanel.show_thinking')}
            hint={i18nT('pages.settings.slackPanel.post_the_model_s_reasoning_as_a_thread_reply_dis')}
            checked={draft.show_thinking}
            onChange={v => upd({ show_thinking: v })}
            disabled={ro}
          />
          {/* "Always use conductor mode": a new thread opens as a Conductor thread
              and a new code channel runs in conductor mode. Drawn only where
              conductor mode is offered (every build but LTS; the server reads the
              same edition lock). */}
          {conductorModeOffered && (
            <div className="border-t border-border mt-3 pt-3" data-testid="slack-conductor-mode">
              <SettingsToggle
                label={i18nT('pages.settings.slackPanel.slackCode.conductor_mode')}
                description={conductorCodeOnly
                  ? i18nT('pages.settings.slackPanel.slackCode.conductor_mode_code_only')
                  : i18nT('pages.settings.slackPanel.slackCode.conductor_mode_desc', { agent: data.code_channel_conductor_agent ?? '' })}
                hint={i18nT('pages.settings.slackPanel.slackCode.conductor_mode_hint')}
                checked={conductorValue}
                // Off is one step; on always covers threads too.
                onChange={v => setDraft(d => (d ? { ...d, code: { ...d.code, conductorMode: v, conductorCodeOnly: false } } : d))}
                disabled={ro || conductorOverlay !== 'absent'}
                configKey="slack.conductor_mode"
              />
              {/* No hand-off: the switch sits beside the unsaved Slack draft. */}
              {conductorOverlay === 'unreadable' && (
                <div className="mt-1" data-testid="slack-conductor-mode-overlay" data-state="unreadable">
                  <ErrorNotice variant="inline" message={i18nT('pages.settings.slackPanel.slackCode.conductor_mode_overlay_unreadable', { path: overlayPath })} />
                </div>
              )}
              {conductorOverlay === 'pinned' && (
                <div className="flex items-start gap-2 rounded-md border border-border bg-bg-elevated px-3 py-2 mt-1" data-testid="slack-conductor-mode-overlay" data-state="pinned">
                  <Info size={12} className="text-muted flex-none mt-0.5" />
                  <span className="text-[12px] text-muted">{conductorValue
                    ? i18nT('pages.settings.slackPanel.slackCode.code_channel_dispatch_overlay_on', { path: overlayPath })
                    : i18nT('pages.settings.slackPanel.slackCode.code_channel_dispatch_overlay_off', { path: overlayPath })}</span>
                </div>
              )}
              {/* On through the earlier code-channel key alone: new code channels
                  run in conductor mode and new threads do not. One click widens
                  it to threads; the switch turns it off. */}
              {conductorCodeOnly && (
                <div className="mt-1" data-testid="slack-conductor-mode-earlier-key">
                  <button
                    type="button"
                    className="text-[12px] text-accent hover:underline bg-transparent border-none p-0 cursor-pointer text-left disabled:opacity-50 disabled:cursor-default disabled:no-underline"
                    disabled={ro}
                    onClick={() => setDraft(d => (d ? { ...d, code: { ...d.code, conductorCodeOnly: false } } : d))}
                  >
                    {i18nT('pages.settings.slackPanel.slackCode.conductor_mode_cover_threads')}
                  </button>
                </div>
              )}
            </div>
          )}
          {/* Optional auto-connect of every new dashboard session, always into
              the owner's bot DM. Off by default: the thread carries the
              session's title and first prompt into Slack. */}
          <div className="border-t border-border mt-3 pt-3">
            <SettingsToggle
              label={i18nT('pages.settings.slackPanel.auto_link_sessions')}
              description={i18nT('pages.settings.slackPanel.auto_link_sessions_desc_summary')}
              hint={i18nT('pages.settings.slackPanel.auto_link_sessions_desc')}
              checked={draft.auto_link_sessions}
              onChange={v => upd({ auto_link_sessions: v })}
              disabled={ro}
              configKey="slack.auto_link_sessions"
            />
          </div>
          {/* Whether conversations that start in Slack are listed in the session
              list. Off by default, which leaves them out of the list only; on,
              with no folder set below, files new ones in a "Slack" folder. */}
          <div className="border-t border-border mt-3 pt-3">
            <SettingsToggle
              label={i18nT('pages.settings.slackPanel.show_in_session_list')}
              description={i18nT('pages.settings.slackPanel.show_in_session_list_desc_summary')}
              hint={i18nT('pages.settings.slackPanel.show_in_session_list_desc')}
              checked={draft.show_in_session_list}
              onChange={v => upd({ show_in_session_list: v })}
              disabled={ro}
              configKey="slack.show_in_session_list"
            />
          </div>
          {/* A folder of the person's choosing. Off, listed Slack conversations
              go into the zero-config "Slack" folder (`slack_session_list.py`),
              so the switch reads as "a different folder", not "file at all". */}
          <div className="border-t border-border mt-3 pt-3">
            <SettingsToggle
              label={i18nT('pages.settings.slackPanel.session_folder_custom')}
              hint={i18nT('pages.settings.slackPanel.session_folder_custom_desc')}
              checked={draft.session_folder_on}
              onChange={v => upd({ session_folder_on: v })}
              disabled={ro}
            />
            {draft.session_folder_on && (
              <div className="mt-4">
                <SettingsInput
                  label={i18nT('pages.settings.botChannelPanel.session_folder_name')}
                  hint={i18nT('pages.settings.botChannelPanel.session_folder_name_desc')}
                  value={draft.session_folder}
                  onChange={v => upd({ session_folder: v })}
                  placeholder={CHANNEL_NAME}
                  disabled={ro}
                />
              </div>
            )}
            {!!data.session_folder && (
              <ChannelFolderBackfill
                namespace="slack"
                folderName={data.session_folder}
                disabled={ro}
                testId="session-folder-backfill"
              />
            )}
          </div>
        </SettingsCard>
      </SettingsSection>

      {/* ── Save (hidden on read-only remote sessions) ── */}
      {!ro && <div className="flex flex-row-reverse flex-wrap items-center gap-3 mt-3 mb-4 max-w-[720px]">
        <Btn primary onClick={handleSave} disabled={saveMut.isPending}>
          {saveMut.isPending ? i18nT('pages.settings.slackPanel.saving') : i18nT('pages.settings.slackPanel.save_slack_settings')}
        </Btn>
        {/* Beside the confirmation too: the header button may be scrolled off
            above the long form. */}
        {reconnectHint && reconnectBtn('slack-reconnect-save-row')}
        {saved && (
          <span className="inline-flex items-center gap-1.5 text-[12px] text-ok">
            <Check size={14} /> {tokensVerified
              ? (reconnectHint ? i18nT('pages.settings.slackPanel.verified_saved_click_reconnect')
                : restartHint ? i18nT('pages.settings.slackPanel.saved_restart_the_gateway_to_apply') : i18nT('pages.settings.slackPanel.verified_and_saved'))
              : reconnectHint ? i18nT('pages.settings.slackPanel.saved_click_reconnect')
                : restartHint ? i18nT('pages.settings.slackPanel.saved_restart_the_gateway_to_apply') : i18nT('pages.settings.slackPanel.saved')}
          </span>
        )}
        {saved && reconnectHint && restartHint && (
          <span className="text-[12px] text-muted">{i18nT('pages.settings.slackPanel.slash_command_needs_restart')}</span>
        )}
        {saved && verifyWarning && (
          <span className="inline-flex items-center gap-1.5 text-[12px] text-warn">
            <AlertTriangle size={14} /> {verifyWarning}
          </span>
        )}
        {/* No hand-off: `botToken` / `appToken` (SecretField drafts, never
            persisted — a successful save clears the ones it sent) and
            the unsaved `draft` are exactly what a failed save did not store; the
            hand-off unmounts this panel and would lose them. */}
        <ErrorNotice message={error} variant="inline" />
      </div>}
    </div>
  )
}
