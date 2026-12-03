import { useState, useEffect, useCallback, useRef, useId } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { ExternalLink, Check, AlertTriangle, Lock } from 'lucide-react'
import { WebexIcon } from '../../components/WebexIcon'
import { SettingsSection, SettingsCard, SettingsInput, SettingsToggle } from '../../components/settings'
import { SecretField } from '../../components/SecretField'
import { Btn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { TagListEditor } from './SlackPanel'
import { api, type WebexConfigData, type WebexConfigSave } from '../../api/client'

import { i18nT } from '../../i18n/t'
import { ChannelFolderBackfill } from './ChannelFolderBackfill'
import { parseWholeNumber } from '../../utils/wholeNumber'
/** Brand name — do-not-translate, so it lives here rather than in the catalog. */
const CHANNEL_NAME = "Webex"
const CREATE_BOT_URL = 'https://developer.webex.com/my-apps/new/bot'
const SETUP_GUIDE = 'https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs/webex-integration.md'

/** Loose email shape check via linear string ops (mirrors the backend —
 *  avoids the polynomially-backtracking regex CodeQL flags). */
function isValidEmail(v: string): boolean {
  if (!v || v.length > 254 || /\s/.test(v)) return false
  const at = v.indexOf('@')
  if (at <= 0 || v.indexOf('@', at + 1) !== -1) return false
  const domain = v.slice(at + 1)
  return domain.slice(1, -1).includes('.')
}

type Draft = {
  enabled: boolean
  allowed_emails: string[]
  allow_group_rooms: boolean
  allowed_room_ids: string[]
  reply_in_thread: boolean
  /** Kept as strings while editing, so a half-typed value is not coerced. */
  soft_threshold_pct: string
  hard_threshold_pct: string
  /** Whether this channel files its sessions in a folder at all (off = unfiled). */
  session_folder_on: boolean
  /** Folder name, kept while the toggle is off so turning it back on restores it. */
  session_folder: string
}

function draftFrom(c: WebexConfigData): Draft {
  return {
    enabled: c.enabled,
    allowed_emails: [...c.allowed_emails],
    allow_group_rooms: !!c.allow_group_rooms,
    allowed_room_ids: [...(c.allowed_room_ids ?? [])],
    reply_in_thread: c.reply_in_thread ?? true,
    soft_threshold_pct: String(c.soft_threshold_pct ?? 80),
    hard_threshold_pct: String(c.hard_threshold_pct ?? 95),
    // A configured name IS the on-state — the backend has one field, where ""
    // means off, so the toggle is derived rather than separately persisted.
    session_folder_on: !!c.session_folder,
    session_folder: c.session_folder ?? '',
  }
}

/** Status pill mirroring the Slack panel's connection states. */
function StatusBadge({ config }: { config: WebexConfigData }) {
  const [dot, text, cls] = config.connected
    ? ['var(--ok)', i18nT('pages.settings.webexPanel.active'), 'text-ok']
    : config.configured
      ? ['var(--warn)', i18nT('pages.settings.webexPanel.not_active'), 'text-warn']
      : ['var(--muted)', i18nT('pages.settings.webexPanel.needs_setup'), 'text-muted']
  return (
    <span className={`inline-flex items-center gap-1.5 text-[12px] font-medium ${cls}`}>
      <span className="w-1.5 h-1.5 rounded-full" style={{ background: dot }} />
      {text}
    </span>
  )
}

/**
 * The bot's startup failure (`connect_error`), kept apart from
 * {@link connectionHint}: it is the outcome of something that FAILED, so it
 * renders through `ErrorNotice`, while the hints describe a state that has not
 * gone wrong yet.
 */
function connectError(config: WebexConfigData): string {
  if (config.connected || !config.connect_error) return ''
  return i18nT('pages.settings.webexPanel.connection_failed', { error: config.connect_error })
}

/** One-line explanation of WHY Webex is not active, with the fix. */
function connectionHint(config: WebexConfigData): string {
  // A startup failure is shown by `connectError`; the status hints would only
  // repeat "not running" under it.
  if (config.connected || config.connect_error) return ''
  if (config.configured) {
    return i18nT('pages.settings.webexPanel.settings_are_saved_but_the_channel_is_not_runnin')
  }
  // A token with no allowed email is the one "misconfigured" state that looks
  // finished: the backend counts the allow-list as part of `configured`, so
  // returning early on `!configured` leaves this operator with no explanation at
  // all while every other channel names the missing piece.
  if (config.bot_token_set && config.enabled && config.allowed_emails.length === 0) {
    return i18nT('pages.settings.webexPanel.empty_allowlist_hint')
  }
  return ''
}

/** Webex channel-integration settings. */
export function WebexPanel() {
  const qc = useQueryClient()
  const { data, isLoading, isError } = useQuery<WebexConfigData>({
    queryKey: ['webex-config'],
    queryFn: api.getWebexConfig,
    retry: false,
    // An ambient focus refetch mid-edit would hand back a fresh `data`
    // object and clobber unsaved edits via the sync effect below.
    refetchOnWindowFocus: false,
  })

  const [draft, setDraft] = useState<Draft | null>(null)
  const [botToken, setBotToken] = useState('')
  const [botClear, setBotClear] = useState(false)
  const [formKey, setFormKey] = useState(0) // bump to remount the secret field after save
  // The save's onSuccess reads the token field as it is when it lands, not as
  // it was when the request started.
  const secretRef = useRef({ botToken, botClear })
  useEffect(() => { secretRef.current = { botToken, botClear } }, [botToken, botClear])
  const [saved, setSaved] = useState(false)
  // The timer that hides the Saved line. One handle, so a later save restarts the
  // six seconds instead of the first save's timer cutting the second one short,
  // and so leaving the panel cancels it.
  const savedTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  useEffect(() => () => clearTimeout(savedTimer.current), [])
  const [restartHint, setRestartHint] = useState(false)
  const [verifyWarning, setVerifyWarning] = useState('')
  const [tokenVerified, setTokenVerified] = useState(false)
  // Two states on purpose: `saveError` is the server's rejection (an error
  // surface), `thresholdError` is a client-side validation hint that never
  // reached the server — routing it through ErrorNotice would offer the agent
  // nothing to diagnose.
  const [saveError, setSaveError] = useState('')
  const [thresholdError, setThresholdError] = useState('')
  const thresholdErrorId = useId()
  // Which threshold the error is about, so only that field is marked invalid.
  const [thresholdErrorField, setThresholdErrorField] = useState<'soft' | 'hard'>('soft')

  // Sync the local draft when server config first arrives. Only the initial
  // load seeds it: a background refetch or a save's invalidation must not
  // discard in-progress edits (including a just-pasted token).
  const syncArmed = useRef(true)
  useEffect(() => {
    if (data && syncArmed.current) {
      syncArmed.current = false
      setDraft(draftFrom(data))
      setBotToken(''); setBotClear(false)
    }
  }, [data])

  const saveMut = useMutation({
    mutationFn: (body: Partial<WebexConfigSave>) => api.saveWebexConfig(body),
    onError: (e: unknown) => {
      let msg = i18nT('pages.settings.webexPanel.save_failed_is_the_gateway_running')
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
      setSaveError(msg)
    },
    onSuccess: (res, vars) => {
      setSaved(true)
      setRestartHint(!!res.restart_required)
      setVerifyWarning(res.verify_warning || '')
      setTokenVerified(!!vars.bot_token && !res.verify_warning)
      // Not re-arming the draft sync: the server took the values we sent, and
      // a reseed would overwrite any field edited while the save was in
      // flight. Only the token just sent is cleared, and only while the field
      // still holds what was sent.
      const s = secretRef.current
      const nextToken = vars.bot_token && s.botToken.trim() === vars.bot_token ? '' : s.botToken
      setBotToken(nextToken)
      if (vars.bot_token_clear) setBotClear(false)
      // Collapse the token field back to its stored preview only when no newer
      // edit is pending in it; a remount would hide it.
      if (!nextToken && !(s.botClear && !vars.bot_token_clear)) setFormKey(k => k + 1)
      // A blank folder name was saved as the channel's own name: show that,
      // unless the field was cleared after a named folder was sent.
      setDraft(d => (d && d.session_folder_on && !d.session_folder.trim() && vars.session_folder === CHANNEL_NAME
        ? { ...d, session_folder: vars.session_folder }
        : d))
      clearTimeout(savedTimer.current)
      savedTimer.current = setTimeout(() => setSaved(false), 6000)
      qc.invalidateQueries({ queryKey: ['webex-config'] })
    },
  })

  const handleSave = useCallback(() => {
    if (!draft) return
    setSaveError('')
    setThresholdError('')
    // The last save's line is about that save. This one has not answered yet, and
    // may be refused or rejected, so the old "Saved." must not stand beside its error.
    clearTimeout(savedTimer.current)
    setSaved(false)
    // Validate the thresholds BEFORE sending. `Number(x) || 80` silently
    // substitutes the default for a typo, and the pair is silently reordered
    // server-side when soft exceeds hard — so a user who typed "8 5", or who
    // inverted the pair, would see a different number appear after a successful
    // save with nothing saying why. The hard threshold governs automatic
    // compaction, so a value the user did not choose changes behaviour they
    // believe they set.
    const soft = parseWholeNumber(draft.soft_threshold_pct)
    const hard = parseWholeNumber(draft.hard_threshold_pct)
    const bad = [
      [soft, i18nT('pages.settings.webexPanel.soft_threshold_must_be_1_to_100'), 'soft'] as const,
      [hard, i18nT('pages.settings.webexPanel.hard_threshold_must_be_1_to_100'), 'hard'] as const,
    ].find(([v]) => v === null || v < 1 || v > 100)
    if (bad) {
      setThresholdErrorField(bad[2])
      setThresholdError(bad[1])
      return
    }
    // Only narrows the type: `bad` above already refused a null.
    if (soft === null || hard === null) return
    if (soft > hard) {
      setThresholdErrorField('soft')
      setThresholdError(i18nT('pages.settings.webexPanel.soft_threshold_must_not_exceed_hard'))
      return
    }
    const payload: Partial<WebexConfigSave> = {
      enabled: draft.enabled,
      allowed_emails: draft.allowed_emails,
      // Off sends "" (the field's off-state); on with a blank name falls back
      // to "Webex", which is what the toggle's description promises.
      allow_group_rooms: draft.allow_group_rooms,
      allowed_room_ids: draft.allowed_room_ids,
      reply_in_thread: draft.reply_in_thread,
      soft_threshold_pct: soft,
      hard_threshold_pct: hard,
      session_folder: draft.session_folder_on ? (draft.session_folder.trim() || CHANNEL_NAME) : '',
    }
    if (botClear) payload.bot_token_clear = true
    else if (botToken.trim()) payload.bot_token = botToken.trim()
    saveMut.mutate(payload)
  }, [draft, botToken, botClear, saveMut])

  if (isLoading) return <p className="text-[13px] text-muted p-4">{i18nT('pages.settings.webexPanel.loading_webex_config')}</p>
  // Nothing to lose here: the form is not mounted in this branch.
  if (isError || !data || !draft) return <ErrorNotice className="m-4" message={i18nT('pages.settings.webexPanel.cannot_load_webex_config_is_the_gateway_running')} askAgent />

  const upd = (patch: Partial<Draft>) => setDraft(d => (d ? { ...d, ...patch } : d))
  const ro = data.read_only
  const startupError = connectError(data)
  const hint = connectionHint(data)

  return (
    <>
      {/* ── Header ── */}
      <div className="flex items-start gap-3 mb-1 mt-1">
        <div className="w-9 h-9 rounded-lg bg-bg-elevated border border-border flex items-center justify-center flex-none text-text">
          <WebexIcon size={20} />
        </div>
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-3 flex-wrap">
            <h3 className="text-[15px] font-semibold text-text-strong">{i18nT('pages.settings.webexPanel.webex')}</h3>
            <StatusBadge config={data} />
          </div>
          <p className="text-[12px] text-muted mt-1">
            {i18nT('pages.settings.webexPanel.talk_to_your_agents_from_cisco_webex_no_public_u')}
          </p>
          {/* No hand-off: `botToken` (SecretField draft, never persisted) and the
              unsaved `draft` (allowed emails, room ids, thresholds, session
              folder) live in this panel's local state — navigating to the chat
              would discard them. */}
          <ErrorNotice message={startupError} className="mt-2" />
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
            {i18nT('pages.settings.webexPanel.webex_settings_are_managed_on_the_machine_runnin')}
          </span>
        </div>
      )}

      {/* ── Credentials guide ── */}
      <SettingsSection title={i18nT('pages.settings.webexPanel.get_your_credentials')}>
        <SettingsCard>
          <p className="text-[13px] text-text m-0">
            {i18nT('pages.settings.webexPanel.create_a_bot_on_the_webex_developer_portal_name')}
          </p>
          <div className="flex items-center gap-2 mt-2 flex-wrap">
            <a
              href={CREATE_BOT_URL}
              target="_blank" rel="noopener noreferrer"
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-[13px] font-medium border transition-all bg-accent text-accent-fg border-accent hover:bg-accent-hover"
            >
              {i18nT('pages.settings.webexPanel.create_webex_bot')} <ExternalLink size={13} />
            </a>
            <a href={SETUP_GUIDE} target="_blank" rel="noopener noreferrer"
              className="inline-flex items-center gap-1.5 text-[13px] font-medium text-accent hover:underline">
              {i18nT('pages.settings.webexPanel.setup_guide')} <ExternalLink size={13} />
            </a>
          </div>
        </SettingsCard>
      </SettingsSection>

      {/* ── Required token ── */}
      <SettingsSection title={i18nT('pages.settings.webexPanel.required')}>
        <SettingsCard index={1}>
          <SecretField
            key={`bot-${formKey}`}
            label={i18nT('pages.settings.webexPanel.webex_bot_token')}
            description={i18nT('pages.settings.webexPanel.bot_access_token_from_developer_webex_com_my_web')}
            placeholder={i18nT('pages.settings.webexPanel.paste_webex_bot_access_token')}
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
            setupLink={{ href: SETUP_GUIDE, label: i18nT('pages.settings.webexPanel.where_to_find_the_bot_token') }}
          />
        </SettingsCard>
      </SettingsSection>

      {/* ── Access ── */}
      <SettingsSection title={i18nT('pages.settings.webexPanel.access')}>
        <SettingsCard index={2}>
          <SettingsToggle
            label={i18nT('pages.settings.webexPanel.enable_webex_channel')}
            hint={i18nT('pages.settings.webexPanel.start_the_channel_at_gateway_boot_when_a_token_i')}
            checked={draft.enabled}
            onChange={v => upd({ enabled: v })}
            disabled={ro}
          />
          <TagListEditor
            label={i18nT('pages.settings.webexPanel.allowed_emails')}
            description={i18nT('pages.settings.channels.empty_allows_nobody')} hint={i18nT('pages.settings.webexPanel.webex_account_emails_permitted_to_dm_the_bot_emp')}
            values={draft.allowed_emails}
            placeholder={i18nT('pages.settings.webexPanel.you_example_com')}
            onChange={v => upd({ allowed_emails: v })}
            validate={isValidEmail}
            readOnly={ro}
          />
          {/* Group spaces are their own decision, and a riskier one: a reply in a
              space is readable by every member, including people the email
              allow-list excludes. Off by default, and the room allow-list is
              deny-all, so the switch alone grants nothing. */}
          <div className="border-t border-border mt-3 pt-3">
            <SettingsToggle
              label={i18nT('pages.settings.webexPanel.allow_group_spaces')}
              description={i18nT('pages.settings.webexPanel.allow_group_spaces_desc_summary')} hint={i18nT('pages.settings.webexPanel.allow_group_spaces_desc')}
              checked={draft.allow_group_rooms}
              onChange={v => upd({ allow_group_rooms: v })}
              disabled={ro}
            />
            {draft.allow_group_rooms && (
              <div className="mt-4">
                <TagListEditor
                  label={i18nT('pages.settings.webexPanel.allowed_room_ids')}
                  description={i18nT('pages.settings.webexPanel.allowed_room_ids_desc_summary')} hint={i18nT('pages.settings.webexPanel.allowed_room_ids_desc')}
                  values={draft.allowed_room_ids}
                  placeholder={i18nT('pages.settings.webexPanel.room_id_placeholder')}
                  onChange={v => upd({ allowed_room_ids: v })}
                  readOnly={ro}
                />
                {/* Amber, not grey: the switch is ON and nothing is answered, so
                    the operator is looking at a configuration that silently does
                    nothing. Same treatment the shared bot panel gives its own
                    empty forum allow-list. */}
                {draft.allowed_room_ids.length === 0 && (
                  <p className="text-[12px] text-warn mt-2 mb-0 flex items-start gap-1.5">
                    <AlertTriangle size={13} className="flex-none mt-0.5" />
                    <span>{i18nT('pages.settings.webexPanel.allowed_room_ids_empty_hint')}</span>
                  </p>
                )}
              </div>
            )}
          </div>
          {/* Optional per-channel session filing. Off by default: Webex
              conversations stay unfiled in the sidebar, as before. */}
          <div className="border-t border-border mt-3 pt-3">
            <SettingsToggle
              label={i18nT('pages.settings.botChannelPanel.file_sessions_in_folder')}
              hint={i18nT('pages.settings.botChannelPanel.file_sessions_in_folder_desc', { channel: CHANNEL_NAME })}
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
                namespace="webex"
                folderName={data.session_folder}
                disabled={ro}
                testId="session-folder-backfill"
              />
            )}
          </div>
        </SettingsCard>
      </SettingsSection>

      {/* ── Behaviour ── */}
      <SettingsSection title={i18nT('pages.settings.webexPanel.behaviour')}>
        <SettingsCard index={3}>
          <SettingsToggle
            label={i18nT('pages.settings.webexPanel.reply_in_thread')}
            hint={i18nT('pages.settings.webexPanel.reply_in_thread_desc')}
            checked={draft.reply_in_thread}
            onChange={v => upd({ reply_in_thread: v })}
            disabled={ro}
          />
          <SettingsInput
            label={i18nT('pages.settings.webexPanel.soft_context_threshold')}
            description={i18nT('pages.settings.webexPanel.soft_context_threshold_desc')}
            value={draft.soft_threshold_pct}
            onChange={v => upd({ soft_threshold_pct: v })}
            placeholder="80"
            disabled={ro}
            invalidMessageId={thresholdError && thresholdErrorField === 'soft' ? thresholdErrorId : undefined}
          />
          <SettingsInput
            label={i18nT('pages.settings.webexPanel.hard_context_threshold')}
            description={i18nT('pages.settings.webexPanel.hard_context_threshold_desc')}
            value={draft.hard_threshold_pct}
            onChange={v => upd({ hard_threshold_pct: v })}
            placeholder="95"
            disabled={ro}
            invalidMessageId={thresholdError && thresholdErrorField === 'hard' ? thresholdErrorId : undefined}
          />
        </SettingsCard>
      </SettingsSection>

      {/* ── Save (hidden on read-only remote sessions) ── */}
      {!ro && <div className="flex flex-row-reverse flex-wrap items-center gap-3 mt-3 mb-4 max-w-[720px]">
        <Btn primary onClick={handleSave} disabled={saveMut.isPending}>
          {saveMut.isPending ? i18nT('pages.settings.webexPanel.saving') : i18nT('pages.settings.webexPanel.save_webex_settings')}
        </Btn>
        {saved && (
          <span className="inline-flex items-center gap-1.5 text-[12px] text-ok">
            <Check size={14} /> {tokenVerified ? (restartHint ? i18nT('pages.settings.webexPanel.verified_with_webex_and_saved_restart_the_gatewa') : i18nT('pages.settings.webexPanel.verified_and_saved')) : restartHint ? i18nT('pages.settings.webexPanel.saved_restart_the_gateway_to_apply') : i18nT('pages.settings.webexPanel.saved')}
          </span>
        )}
        {saved && verifyWarning && (
          <span className="inline-flex items-center gap-1.5 text-[12px] text-warn">
            <AlertTriangle size={14} /> {verifyWarning}
          </span>
        )}
        {/* Client-side validation hint (the thresholds never left the browser) —
            not an error surface, so it stays plain text rather than ErrorNotice. */}
        {thresholdError && (
          <span id={thresholdErrorId} role="alert" className="inline-flex items-center gap-1.5 text-[12px] text-danger">
            <AlertTriangle size={14} aria-hidden="true" /> {thresholdError}
          </span>
        )}
        {/* No hand-off: `botToken` (SecretField draft, never persisted) and the
            unsaved `draft` are exactly what a failed save did not store — the
            hand-off unmounts this panel and would lose them. Same shape as
            SlackPanel's save row. */}
        <ErrorNotice message={saveError} variant="inline" />
      </div>}
    </>
  )
}
