/**
 * The pages a Bot's Channels tab pushes (`BotChannelsTab`): one connection's page,
 * its Connection settings page, and the Connect page for a chat app it does not
 * have yet. Each shows only what the saved entry does today: one sender list for
 * direct messages and channels alike, and one channel list where an empty list is
 * every channel. Every edit sends only the ids it adds or removes, so the gateway
 * applies it to the list as it is now and nothing else in the entry moves.
 */
import { useState, type ReactNode } from 'react'
import { useMutation, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { ExternalLink, Hash, KeyRound, Plus, Trash2, UserRound, Users, X } from 'lucide-react'
import { api } from '../../api/client'
import type { BotChannelConnection, BotChannelSave, BotChannelsRead } from '../../api/client/agents'
import { apiErrorCode } from '../../api/apiError'
import { Btn, IconButton, Input } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import SegmentedControl from '../../components/SegmentedControl'
import { useConfirm } from '../../components/ConfirmDialog'
import { ChannelBrandIcon } from '../../components/ChannelBrandIcon'
import { Dialog, DialogBody, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '../../components/ui/dialog'
import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'
import {
  BotChannelRestartConnection,
  BotChannelsRestart,
  CHANNEL_FORMS,
  CHANNEL_ID_EXAMPLE,
  ID_EXAMPLE,
  botChannelsQueryKey,
  canStartTurns,
  hasToken,
  needsTokens,
  relayListens,
  roleWord,
  saveErrorText,
  senderIds,
  senderList,
  statusLine,
  waitsForRestart,
  ListenRulesNote,
} from './BotChannelsSection'
import BotChannelWecomNotes from './BotChannelWecomNotes'
import { Section } from './CrewGoals'
import { Row, RowGroup, RowIcon, RowText } from './profileRow'

type TFn = ReturnType<typeof useTranslation>['t']

/** What the Bot's entry stands for when one sender is `*`. */
const EVERYONE = '*'

/** The shared context every page takes. */
export interface ChannelPageCtx {
  slug: string
  member: string
  /** The Bot's display name. */
  name: string
  read: BotChannelsRead
}

/** A refusal in plain words, with the one code only these pages can get. */
function errorText(e: unknown, t: TFn, name: string, kind: string): string {
  if (apiErrorCode(e) === 'last_conversation') return t('pages.membersPage.bot_channels_err_last_channel')
  return saveErrorText(e, t, name, CHANNEL_FORMS[kind])
}

/** A connection's line on its row and its page. A Slack connection listing nobody
 *  says so: with this tab's save rule a new one starts that way. */
export function connectionStatus(c: BotChannelConnection, read: BotChannelsRead, t: TFn, previewOn: (kind: string) => boolean): string {
  const line = statusLine(c, read.slack_transport === 'relay', t, read.live === true, previewOn)
  // Under listening rules the sender list stays empty whoever the rules let in.
  if (c.channel_type === 'slack' && c.allow_senders.length === 0 && c.listen_state !== 'active' && line === t('pages.membersPage.bot_channels_status_connected')) {
    return t('pages.membersPage.bot_channels_hears_nobody')
  }
  return line
}

/** A save the gateway wrote but the running host did not take (`not_applied`): read
 *  the connections again, so the saved entry shows with its restart state. */
function refetchIfWritten(e: unknown, queryClient: QueryClient, ctx: ChannelPageCtx) {
  if (apiErrorCode(e) === 'not_applied') void queryClient.invalidateQueries({ queryKey: botChannelsQueryKey(ctx.slug, ctx.member) })
}

/** One edit of the saved connection: the ids added or removed, or its tokens. */
function useConnectionSave(ctx: ChannelPageCtx, c: BotChannelConnection, onSaved?: () => void) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (edit: Partial<BotChannelSave>) => api.saveBotChannel(ctx.slug, c.channel_type, {
      member: ctx.member,
      create: false,
      // The row this page was read from: never applied to a connection that replaced it.
      entry: c.entry,
      tokens: {},
      ...edit,
    }),
    onSuccess: (data: BotChannelsRead) => {
      queryClient.setQueryData(botChannelsQueryKey(ctx.slug, ctx.member), data)
      onSaved?.()
    },
    onError: (e) => refetchIfWritten(e, queryClient, ctx),
  })
}

/** A short act with one field: add a person, add a channel, replace a token. */
function FieldDialog({ title, placeholder, hints = [], secret, initial = '', suggest, busy, error, onSave, onClose, testId }: {
  title: string
  placeholder: string
  /** Lines under the field, each read with it. */
  hints?: string[]
  secret?: boolean
  initial?: string
  /** A value the gateway already knows, offered on a button and never filled in unasked. */
  suggest?: { label: string; value: string }
  busy: boolean
  error: string | null
  onSave: (value: string) => void
  onClose: () => void
  testId: string
}) {
  const { t } = useTranslation()
  const held = useOwnerOnlyAction('bot_channels.connect')
  const [value, setValue] = useState(initial)
  const canSave = !busy && !held && value.trim() !== initial.trim()
  return (
    <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose() }}>
      <DialogContent maxWidth={420} data-testid={testId}>
        <DialogHeader><DialogTitle>{title}</DialogTitle></DialogHeader>
        <DialogBody>
          <form className="flex flex-col gap-2" onSubmit={(e) => { e.preventDefault(); if (canSave) onSave(value) }}>
            <Input
              autoFocus
              type={secret ? 'password' : 'text'}
              autoComplete="off"
              spellCheck={false}
              value={value}
              placeholder={placeholder}
              aria-label={title}
              aria-describedby={hints.length ? hints.map((_, i) => `${testId}-hint-${i}`).join(' ') : undefined}
              onChange={(e) => setValue(e.target.value)}
              data-testid={`${testId}-input`}
            />
            {suggest && value.trim() !== suggest.value && (
              <Btn type="button" className="self-start border-0 bg-transparent hover:bg-transparent px-0 py-0 text-[12px] text-accent hover:underline" onClick={() => setValue(suggest.value)} data-testid={`${testId}-suggest`}>
                {suggest.label}
              </Btn>
            )}
            {/* Index keys: a fixed list of lines that never reorders. */}
            {hints.map((h, i) => <span key={i} id={`${testId}-hint-${i}`} className="text-[12px] text-muted">{h}</span>)}
            <ErrorNotice message={error} askAgent={false} testId={`${testId}-error`} />
          </form>
        </DialogBody>
        <DialogFooter>
          <Btn disabled={busy} onClick={onClose} data-testid={`${testId}-cancel`}>{t('pages.membersPage.bot_channels_cancel')}</Btn>
          <Btn primary busy={busy} disabled={!canSave} onClick={() => onSave(value)} data-testid={`${testId}-save`}>
            {t('pages.membersPage.bot_channels_save')}
          </Btn>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

/** A listed id with its remove button at the trailing edge. */
function ItemRow({ icon, label, sub, removeLabel, onRemove, disabled, testId }: {
  icon: ReactNode
  label: string
  sub?: string
  /** Absent: this id cannot be removed here (the last channel). */
  removeLabel?: string
  onRemove: () => void
  disabled: boolean
  testId: string
}) {
  return (
    <div className="flex items-center gap-3 w-full px-3.5 py-3 border-t border-border first:border-t-0" data-testid={testId}>
      <RowIcon icon={icon} />
      <RowText label={label} sub={sub} wrap />
      {removeLabel && (
        <IconButton
          variant="danger"
          onClick={onRemove}
          disabled={disabled}
          aria-label={removeLabel}
          className="w-8 h-8 shrink-0 grid place-items-center rounded-full focus-ring"
          data-testid={`${testId}-remove`}
        >
          <X size={15} aria-hidden="true" />
        </IconButton>
      )}
    </div>
  )
}

/** The first letter of a name, as the row's face. */
const initial = (label: string) => <span className="text-[13px] font-semibold">{label.slice(0, 1).toUpperCase()}</span>

/** One connection's page: its status (the door to its Connection settings), who it
 *  hears, and on Slack which channels. */
export function ConnectionPage({ ctx, connection: c, previewOn, onOpenSettings }: {
  ctx: ChannelPageCtx
  connection: BotChannelConnection
  previewOn: (kind: string) => boolean
  onOpenSettings: () => void
}) {
  const { t } = useTranslation()
  const held = useOwnerOnlyAction('bot_channels.connect')
  const form = CHANNEL_FORMS[c.channel_type]
  const relay = ctx.read.slack_transport === 'relay' && c.channel_type === 'slack'
  // The Trust line, by the Profile dialog's rule: WeCom's only once the host proves a message live.
  const provesLive = ctx.read.proves_live === true
  const previewOnNow = previewOn(c.channel_type)
  const trustHint = c.channel_type !== 'wecom' || (provesLive && previewOnNow && canStartTurns(c, previewOnNow))
  const [dialog, setDialog] = useState<'person' | 'channel' | null>(null)
  const { confirm, confirmDialog } = useConfirm()
  const close = () => { setDialog(null); save.reset() }
  const save = useConnectionSave(ctx, c, () => setDialog(null))
  // A remove is a one-tap save; its refusal shows on the page, not in a dialog.
  const quick = useConnectionSave(ctx, c)
  const busy = save.isPending || quick.isPending
  const slack = c.channel_type === 'slack'
  const ids = (text: string) => (slack ? senderIds(text) : senderList(text))
  const named = new Map((c.senders ?? []).map((s) => [s.id, s]))
  const conversations = c.allow_conversations ?? []
  const everyChannel = conversations.length === 0
  const everyoneLabel = t('pages.membersPage.bot_channels_everyone')
  const error = (m: typeof save) => (m.error ? errorText(m.error, t, ctx.name, c.channel_type) : null)
  // Widening to every channel asks first; a refusal then shows on the page.
  const askAll = async () => {
    const yes = await confirm({
      title: t('pages.membersPage.bot_channels_all_title'),
      body: t('pages.membersPage.bot_channels_all_body'),
      confirmLabel: t('pages.membersPage.bot_channels_all'),
      danger: false,
      primary: true,
    })
    if (yes) quick.mutate({ allow_conversations: [] })
  }
  // The connection's own restart, right under the status that asks for it.
  // Stored rules not read now wait for the switch or a gateway restart, not this one.
  const restartHere = c.restart_needed && ctx.read.live === true && c.valid && !c.refused && !c.held && !c.bot_id_changed && !needsTokens(c, relay)
    && (!c.listen_rules || c.listen_state === 'active')
  return (
    <div className="flex flex-col gap-3" data-testid="bot-channel-page">
      <RowGroup>
        <Row
          icon={<ChannelBrandIcon channel={c.channel_type} size={16} />}
          // Its own line only: the empty people list below says when it hears nobody.
          label={statusLine(c, ctx.read.slack_transport === 'relay', t, ctx.read.live === true, previewOn)}
          // Under the state, so a long state keeps the row's width and the door is named.
          sub={t('pages.membersPage.bot_channels_settings')}
          wrap
          onClick={onOpenSettings}
          testId="bot-channel-page-status"
        />
      </RowGroup>
      {restartHere && <BotChannelRestartConnection slug={ctx.slug} member={ctx.member} connection={c} channel={form?.label(t) ?? c.channel_type} />}
      <ErrorNotice message={error(quick)} askAgent onDismiss={() => quick.reset()} testId="bot-channel-page-error" />
      {/* Under listening rules the lists below are the stored stand-in an older build
          reads as nobody, not who the Bot hears: this page does not edit the rules. */}
      {/* Stored rules, read or not: a list edit here would replace them, so none is offered. */}
      {c.listen_rules && (
        <Section flush title={t('pages.membersPage.bot_channels_listen_rules_title')} icon={Users} tone="accent" testId="bot-channel-listen-rules">
          <p className="m-0 px-3.5 py-3 text-[13px] text-muted"><ListenRulesNote c={c} /></p>
        </Section>
      )}
      {!c.listen_rules && (
      <Section flush title={t('pages.membersPage.bot_channels_reach_title')} icon={Users} tone="accent" testId="bot-channel-people">
        {c.allow_senders.map((id) => {
          const sender = named.get(id)
          const label = id === EVERYONE ? everyoneLabel : sender?.name || id
          return (
            <ItemRow
              key={id}
              icon={id === EVERYONE ? <Users size={16} /> : initial(label)}
              label={label}
              // A named person shows the id under the name, and on Slack the role alone.
              sub={id === EVERYONE ? undefined : [sender?.name ? id : '', sender ? (sender.status === 'owner' ? t('pages.membersPage.bot_channels_sender_owner') : roleWord(sender.role, t)) : ''].filter(Boolean).join(' · ') || undefined}
              removeLabel={t('pages.membersPage.bot_channels_remove_item', { name: label })}
              onRemove={() => quick.mutate({ remove_senders: [id] })}
              disabled={busy || held}
              testId={`bot-channel-person-${id}`}
            />
          )
        })}
        {/* Nobody listed hears nobody, a direct message included: say so where people go. */}
        {c.allow_senders.length === 0 && (
          // Saved but not running yet: the host may still hear the people it started with.
          <p className="m-0 px-3.5 py-3 text-[13px] text-muted" data-testid="bot-channel-people-none">
            {t(c.restart_needed ? 'pages.membersPage.bot_channels_people_none_pending' : 'pages.membersPage.bot_channels_people_none')}
          </p>
        )}
        <Row icon={<Plus size={16} />} label={t('pages.membersPage.bot_channels_add_person')} onClick={() => setDialog('person')} disabled={held} testId="bot-channel-add-person" />
        {c.channel_type === 'wecom' && <BotChannelWecomNotes slug={ctx.slug} member={ctx.member} name={ctx.name} connection={c} provesLive={provesLive} previewOnNow={previewOnNow} />}
      </Section>
      )}
      {form?.slackRules && !c.listen_rules && (
        <Section flush title={t('pages.membersPage.bot_channels_title')} icon={Hash} tone="info" testId="bot-channel-channels">
          {/* Over the relay a Bot hears only the channels it lists: no "All". */}
          {!relay && (
            <div className="px-3.5 py-2.5">
              <SegmentedControl<'chosen' | 'all'>
                segments={[
                  { key: 'chosen', label: t('pages.membersPage.bot_channels_chosen') },
                  { key: 'all', label: t('pages.membersPage.bot_channels_all') },
                ]}
                value={everyChannel ? 'all' : 'chosen'}
                // Neither side saves on its own: All asks first, Chosen starts with one channel.
                onChange={(v) => { if (v === 'all' && !everyChannel) void askAll(); if (v === 'chosen' && everyChannel) setDialog('channel') }}
                layoutId="bot-channel-scope"
                ariaLabel={t('pages.membersPage.bot_channels_title')}
                wrap="hug"
                collapse={false}
              />
            </div>
          )}
          {conversations.map((id) => (
            <ItemRow
              key={id}
              icon={<Hash size={16} />}
              label={id}
              // The last one stays: an empty list is every channel.
              removeLabel={conversations.length > 1 ? t('pages.membersPage.bot_channels_remove_item', { name: id }) : undefined}
              onRemove={() => quick.mutate({ remove_conversations: [id] })}
              disabled={busy || held}
              testId={`bot-channel-conversation-${id}`}
            />
          ))}
          {/* Over the relay the list is the only way in, so it can always grow. */}
          {(!everyChannel || relay) && (
            <Row icon={<Plus size={16} />} label={t('pages.membersPage.bot_channels_add_channel')} onClick={() => setDialog('channel')} disabled={held} testId="bot-channel-add-channel" />
          )}
        </Section>
      )}
      {dialog === 'person' && (
        <FieldDialog
          title={t('pages.membersPage.bot_channels_add_person')}
          placeholder={form?.idExample ?? ID_EXAMPLE}
          // What a listed sender may do, and on Slack what * lets other bots do: as the Profile dialog says.
          hints={[
            form?.sendersHint ? form.sendersHint(t) : t('pages.membersPage.bot_channels_senders_hint'),
            ...(form && trustHint ? [form.trustHint(t)] : []),
            ...(form?.slackRules ? [t('pages.membersPage.bot_channels_senders_bot_limit_hint')] : []),
          ]}
          busy={save.isPending}
          error={error(save)}
          onSave={(v) => save.mutate({ add_senders: ids(v) })}
          onClose={close}
          testId="bot-channel-person-dialog"
        />
      )}
      {dialog === 'channel' && (
        <FieldDialog
          title={t('pages.membersPage.bot_channels_add_channel')}
          placeholder={CHANNEL_ID_EXAMPLE}
          hints={[t('pages.membersPage.bot_channels_add_channel_hint')]}
          busy={save.isPending}
          error={error(save)}
          onSave={(v) => save.mutate({ add_conversations: senderList(v) })}
          onClose={close}
          testId="bot-channel-channel-dialog"
        />
      )}
      {confirmDialog}
    </div>
  )
}

/** A connection's tokens, its owner id (Slack), its restart and its removal. */
export function ConnectionSettingsPage({ ctx, connection: c, onNotice }: {
  ctx: ChannelPageCtx
  connection: BotChannelConnection
  /** A removal the gateway wrote but did not apply: the tab keeps saying so after
   *  this page closes with the removed entry. */
  onNotice: (text: string) => void
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const held = useOwnerOnlyAction('bot_channels.connect')
  const form = CHANNEL_FORMS[c.channel_type]
  const channel = form.label(t)
  const relay = ctx.read.slack_transport === 'relay' && c.channel_type === 'slack'
  const live = ctx.read.live === true
  const [dialog, setDialog] = useState<string | null>(null)
  const { confirm, confirmDialog } = useConfirm()
  const save = useConnectionSave(ctx, c, () => setDialog(null))
  const remove = useMutation({
    mutationFn: () => api.removeBotChannel(ctx.slug, c.channel_type, ctx.member, c.entry),
    // The tab closes this page once the entry is gone from the read.
    onSuccess: (data: BotChannelsRead) => queryClient.setQueryData(botChannelsQueryKey(ctx.slug, ctx.member), data),
    onError: (e) => {
      if (apiErrorCode(e) === 'not_applied') onNotice(errorText(e, t, ctx.name, c.channel_type))
      refetchIfWritten(e, queryClient, ctx)
    },
  })
  const close = () => { setDialog(null); save.reset(); remove.reset() }
  const askRemove = async () => {
    remove.reset()
    const yes = await confirm({
      title: t('pages.membersPage.bot_channels_remove_title', { channel }),
      body: t(live ? 'pages.membersPage.bot_channels_remove_body_live' : 'pages.membersPage.bot_channels_remove_body', { name: ctx.name, channel, settings: t('nav.settings'), secrets: t('settings.tabs.secrets.label') }),
      confirmLabel: t('pages.membersPage.bot_channels_remove'),
    })
    if (yes) remove.mutate()
  }
  const saved = t('pages.membersPage.bot_channels_saved')
  const notSet = t('pages.membersPage.bot_channels_not_set')
  // The same restart the Profile tab's group offers for this one connection.
  const restartable = live && c.valid && !c.refused && !c.held && !c.bot_id_changed && !needsTokens(c, relay)
  const productRestart = (!live && waitsForRestart(c, relay)) || c.held === 'builtin_same_bot' || (!live && c.taken_over)
  return (
    <div className="flex flex-col gap-3" data-testid="bot-channel-settings-page">
      {!relay && (
        <RowGroup>
          {form.tokens.map((f) => (
            <Row
              key={f.id}
              icon={<KeyRound size={16} />}
              label={f.label(t)}
              value={hasToken(c, f.id) ? saved : notSet}
              onClick={() => setDialog('tokens')}
              disabled={held}
              testId={`bot-channel-token-${f.id}`}
            />
          ))}
        </RowGroup>
      )}
      {form.slackRules && (
        <RowGroup>
          <Row icon={<UserRound size={16} />} label={t('pages.membersPage.bot_channels_owner')} value={c.owner_id || notSet} onClick={() => setDialog('owner')} disabled={held} testId="bot-channel-owner" />
        </RowGroup>
      )}
      {restartable && <BotChannelRestartConnection slug={ctx.slug} member={ctx.member} connection={c} channel={channel} />}
      {productRestart && <BotChannelsRestart />}
      {/* A refused removal stays on the page; nothing was typed, so the hand-off loses nothing. */}
      <ErrorNotice message={remove.error ? errorText(remove.error, t, ctx.name, c.channel_type) : null} askAgent onDismiss={() => remove.reset()} testId="bot-channel-remove-error" />
      {/* Apart from the rest: it takes the connection away. */}
      <Btn danger className="self-start mt-2 gap-1.5" disabled={held} onClick={() => { void askRemove() }} data-testid="bot-channel-remove">
        <Trash2 size={14} aria-hidden="true" />
        {t('pages.membersPage.bot_channels_remove')}
      </Btn>
      {dialog === 'tokens' && (
        <TokensDialog ctx={ctx} connection={c} onClose={close} />
      )}
      {dialog === 'owner' && (
        <FieldDialog
          title={t('pages.membersPage.bot_channels_owner')}
          placeholder={ID_EXAMPLE}
          hints={[t('pages.membersPage.bot_channels_owner_hint')]}
          initial={c.owner_id ?? ''}
          // The built-in Slack's owner id may be of another workspace: offered, never filled in.
          suggest={ctx.read.saved_owner_id ? { label: t('pages.membersPage.bot_channels_owner_use_saved', { id: ctx.read.saved_owner_id }), value: ctx.read.saved_owner_id } : undefined}
          busy={save.isPending}
          error={save.error ? errorText(save.error, t, ctx.name, c.channel_type) : null}
          onSave={(v) => save.mutate({ owner_id: v.trim() })}
          onClose={close}
          testId="bot-channel-owner-dialog"
        />
      )}
      {confirmDialog}
    </div>
  )
}

/** A connection's tokens, all in one save: a pair that belongs together (a new
 *  Bot ID with its Secret, both Slack tokens after the relay) is never split. A
 *  field left empty keeps the stored token; one with none stored must be filled. */
function TokensDialog({ ctx, connection: c, onClose }: {
  ctx: ChannelPageCtx
  connection: BotChannelConnection
  onClose: () => void
}) {
  const { t } = useTranslation()
  const held = useOwnerOnlyAction('bot_channels.connect')
  const form = CHANNEL_FORMS[c.channel_type]
  const [tokens, setTokens] = useState<Record<string, string>>({})
  const save = useConnectionSave(ctx, c, onClose)
  const typed = Object.fromEntries(form.tokens.map((f) => [f.id, (tokens[f.id] ?? '').trim()]).filter(([, v]) => v))
  const missing = form.tokens.some((f) => !hasToken(c, f.id) && !typed[f.id])
  const canSave = !save.isPending && !held && Object.keys(typed).length > 0 && !missing
  const title = t('pages.membersPage.bot_channels_dialog_edit', { channel: form.label(t) })
  return (
    <Dialog open onOpenChange={(open) => { if (!open && !save.isPending) onClose() }}>
      <DialogContent maxWidth={420} data-testid="bot-channel-token-dialog">
        <DialogHeader><DialogTitle>{title}</DialogTitle></DialogHeader>
        <DialogBody>
          <form id="bot-channel-token-form" className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); if (canSave) save.mutate({ tokens: typed }) }}>
            {form.tokens.map((f, i) => (
              <label key={f.id} className="flex flex-col gap-1">
                <span className="text-[13px] text-text">{f.label(t)}</span>
                <Input
                  autoFocus={i === 0}
                  type="password"
                  autoComplete="off"
                  spellCheck={false}
                  value={tokens[f.id] ?? ''}
                  // Held while the save runs, so what is saved is what is shown.
                  disabled={save.isPending}
                  placeholder={hasToken(c, f.id) ? t('pages.membersPage.bot_channels_token_kept') : `${f.prefix}…`}
                  aria-describedby={`bot-channel-token-${f.id}-hint`}
                  onChange={(e) => { if (save.isError) save.reset(); setTokens((prev) => ({ ...prev, [f.id]: e.target.value })) }}
                  // Enter saves from either field: two fields alone do not submit a form.
                  onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); if (canSave) save.mutate({ tokens: typed }) } }}
                  data-testid={`bot-channel-token-dialog-${f.id}`}
                />
                <span id={`bot-channel-token-${f.id}-hint`} className="text-[12px] text-muted">{f.where(t)}</span>
              </label>
            ))}
            <ErrorNotice message={save.error ? errorText(save.error, t, ctx.name, c.channel_type) : null} askAgent={false} testId="bot-channel-token-dialog-error" />
          </form>
        </DialogBody>
        <DialogFooter>
          <Btn disabled={save.isPending} onClick={onClose} data-testid="bot-channel-token-dialog-cancel">{t('pages.membersPage.bot_channels_cancel')}</Btn>
          {/* The form's own submit, so Enter in either field saves too. */}
          <Btn type="submit" form="bot-channel-token-form" primary busy={save.isPending} disabled={!canSave} data-testid="bot-channel-token-dialog-save">
            {t('pages.membersPage.bot_channels_save')}
          </Btn>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

/** Connect a chat app: its tokens only. The new connection lists nobody, so it
 *  hears nobody until a person is added on its page. */
export function ConnectPage({ ctx, kind, onConnected }: {
  ctx: ChannelPageCtx
  kind: string
  onConnected: (data: BotChannelsRead) => void
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const held = useOwnerOnlyAction('bot_channels.connect')
  const form = CHANNEL_FORMS[kind]
  const channel = form.label(t)
  const relay = ctx.read.slack_transport === 'relay' && kind === 'slack'
  const [tokens, setTokens] = useState<Record<string, string>>({})
  const [conversations, setConversations] = useState('')
  const tokenForms = relay ? [] : form.tokens
  const save = useMutation({
    mutationFn: () => api.saveBotChannel(ctx.slug, kind, {
      member: ctx.member,
      create: true,
      tokens: Object.fromEntries(tokenForms.map((f) => [f.id, (tokens[f.id] ?? '').trim()]).filter(([, v]) => v)),
      allow_senders: [],
      // Over the relay a Bot hears only the channels it lists, so it needs one now.
      ...(relay ? { allow_conversations: senderList(conversations) } : {}),
    }),
    onSuccess: (data: BotChannelsRead) => {
      queryClient.setQueryData(botChannelsQueryKey(ctx.slug, ctx.member), data)
      onConnected(data)
    },
    // Written but not running: the list shows the saved entry, so a retry is not refused.
    onError: (e) => refetchIfWritten(e, queryClient, ctx),
  })
  const canSave = !save.isPending && !held
    && tokenForms.every((f) => (tokens[f.id] ?? '').trim())
    && (!relay || relayListens(senderList(conversations)))
  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(e) => { e.preventDefault(); if (canSave) save.mutate() }}
      data-testid="bot-channel-connect-page"
    >
      {!relay && form.createAppUrl && (
        <div className="flex flex-col gap-1.5">
          <span className="text-[13px] text-text">{t('pages.membersPage.bot_channels_create_app_body', { channel })}</span>
          <a
            href={form.createAppUrl(ctx.name)}
            target="_blank"
            rel="noopener noreferrer"
            className="self-start inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-[13px] font-medium border border-accent bg-accent text-accent-fg hover:bg-accent-hover transition-all focus-ring"
            data-testid="bot-channel-create-app"
          >
            {t('pages.membersPage.bot_channels_create_app', { channel })} <ExternalLink size={13} aria-hidden="true" />
          </a>
        </div>
      )}
      {tokenForms.map((f) => (
        <label key={f.id} className="flex flex-col gap-1">
          <span className="text-[13px] text-text">{f.label(t)}</span>
          <Input
            type="password"
            autoComplete="off"
            spellCheck={false}
            value={tokens[f.id] ?? ''}
            placeholder={`${f.prefix}…`}
            aria-describedby={`bot-channel-connect-${f.id}-hint`}
            onChange={(e) => { save.reset(); setTokens((prev) => ({ ...prev, [f.id]: e.target.value })) }}
            data-testid={`bot-channel-connect-${f.id}`}
          />
          <span id={`bot-channel-connect-${f.id}-hint`} className="text-[12px] text-muted">{f.where(t)}</span>
        </label>
      ))}
      {relay && (
        <label className="flex flex-col gap-1">
          <span className="text-[13px] text-text">{t('pages.membersPage.bot_channels_conversations')}</span>
          <Input
            value={conversations}
            spellCheck={false}
            placeholder={CHANNEL_ID_EXAMPLE}
            aria-describedby="bot-channel-connect-conversations-hint"
            onChange={(e) => { save.reset(); setConversations(e.target.value) }}
            data-testid="bot-channel-connect-conversations"
          />
          <span id="bot-channel-connect-conversations-hint" className="text-[12px] text-muted">{t('pages.membersPage.bot_channels_relay_conversations_hint')}</span>
        </label>
      )}
      <ErrorNotice
        title={t('pages.membersPage.bot_channels_save_error')}
        message={save.error ? errorText(save.error, t, ctx.name, kind) : null}
        askAgent={false}
        testId="bot-channel-connect-error"
      />
      <Btn type="submit" primary className="self-start" busy={save.isPending} disabled={!canSave} data-testid="bot-channel-connect-save">
        {t('pages.membersPage.bot_channels_connect', { channel })}
      </Btn>
    </form>
  )
}
