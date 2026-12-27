/**
 * Bot messaging parts: a channel row, the conversation, its details panel and the
 * New channel dialog. Data and actions come from `useBotMessaging.ts`, which reads
 * everything through `botMessagingApi`.
 */
import { useComposerSendMode } from '../../../hooks/useComposerSendMode'
import { useComposerSpellcheck } from '../../../hooks/useComposerSpellcheck'
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { useEarlierHistoryWalk, type EarlierWalkSource } from '../../../chat-core/transcript/useEarlierHistoryWalk'
import { AtSign, Hash, Info, Lock, Plus, SmilePlus, X } from 'lucide-react'

import { Btn, Checkbox, Input, PanelSectionHeader, SendBtn } from '../../../components/ui'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '../../../components/ui/dropdown-menu'
import { NativeSelect, NativeSelectOption } from '../../../components/ui/native-select'
import Clickable from '../../../components/Clickable'
import CrewAvatar from '../../../components/CrewAvatar'
import ErrorNotice from '../../../components/ErrorNotice'
import { useEscapeLayer } from '../../../hooks/useEscapeLayer'
import { useImeGuard } from '../../../hooks/useImeGuard'
import Modal from '../../../components/Modal'
import { ApiError } from '../../../api/apiError'
import { fmtTime } from '../../../i18n/format'
import { reportForError } from '../../../utils/errorReport'
import type { BotMessagingStatus, Conversation as Channel, ListenMode, Msg } from './botMessagingApi'
import { REACTION_EMOJI } from './reactionEmoji'
import { HomeRow, asChatRows, channelName } from './BotHomeRows'
import { EdgeFade } from '../../../app-sdk/ChatScrollChrome'
import {
  botMessagingView, useConversation, useBotMessagingActions, useBotMessagingDraftHeld, useBotMessagingReadError, getBotMessagingDraft, setBotMessagingDraft, useBotMessagingDraft, setBotMessagingSendFailed, useBotMessagingSendFailed, useBotMessagingStatus, useBotMessagingStatusFailed, useBotMessagingUsers, useBotMessagingView, useMessages, useTimeline,
} from './useBotMessaging'

/** An action whose failure the surface shows: `run` starts it, `failed` says it failed. */
function useAction(): { failed: boolean; run: (p: Promise<unknown>) => void } {
  const [failed, setFailed] = useState(false)
  return {
    failed,
    run: p => { setFailed(false); p.catch(() => setFailed(true)) },
  }
}

/** A channel's name; a DM's, the other members seen from `bot`; a home channel's, its Bot's. */
function useTitle(c: Channel, bot: string | null): string {
  const { name } = useBotMessagingUsers()
  // A home channel speaks for its Bot: "Message radar", never its stored id.
  if (c.homeOf) return name(c.homeOf)
  if (c.kind !== 'dm') return c.name
  const others = c.members.filter(m => m !== bot)
  return bot ? others.map(name).join(', ') : c.members.map(name).join(' · ')
}

// A reaction is drawn as the emoji its stored value names (reactionEmoji.ts), so a
// button looks like the reaction it adds; its translated name labels it.
/** A quick reaction's name in the reader's language, which its label shows instead
 *  of the stored key ("party popper", never "tada"). */
function reactionName(name: string, t: (key: string) => string): string {
  switch (name) {
    case 'thumbs-up': return t('pages.botMessaging.reaction_thumbs_up')
    case 'eyes': return t('pages.botMessaging.reaction_eyes')
    case 'tada': return t('pages.botMessaging.reaction_tada')
    default: return name
  }
}
const QUICK_REACTIONS = ['thumbs-up', 'eyes', 'tada']
function ReactionGlyph({ name }: { name: string }) {
  const glyph = REACTION_EMOJI.get(name)
  // A name with no glyph shows as its name, never as another reaction.
  if (!glyph) return <span className="text-[11px]" data-testid="bot-messaging-reaction-name">:{name}:</span>
  return <span className="text-[14px] leading-none" aria-hidden="true" data-testid="bot-messaging-reaction-emoji">{glyph}</span>
}

function Face({ id, size = 32 }: { id: string; size?: number }) {
  const { isBot, name } = useBotMessagingUsers()
  if (isBot(id)) return <CrewAvatar seed={id} size={size} className="shrink-0" />
  return (
    <span
      className="shrink-0 grid place-items-center rounded-full bg-info-subtle text-info-text font-semibold"
      style={{ width: size, height: size, fontSize: Math.max(10, Math.round(size * 0.42)) }}
      aria-hidden="true"
    >
      {name(id).slice(0, 1).toUpperCase()}
    </span>
  )
}

function BotTag() {
  const { t } = useTranslation()
  return <span className="ml-1.5 rounded px-1 py-px text-[10px] font-semibold tracking-wide bg-bg-hover text-muted">{t('pages.botMessaging.bot_tag')}</span>
}

function ChannelIcon({ c }: { c: Channel }) {
  if (c.kind === 'dm') return <AtSign className="lucide-inline shrink-0" aria-hidden="true" />
  if (c.private) return <Lock className="lucide-inline shrink-0" aria-hidden="true" />
  return <Hash className="lucide-inline shrink-0" aria-hidden="true" />
}

export function ChannelRow({ c, bot, active, onOpen }: { c: Channel; bot: string | null; active: boolean; onOpen: () => void }) {
  const title = useTitle(c, bot)
  return (
    <Clickable
      onClick={onOpen}
      aria-current={active || undefined}
      data-testid="bot-messaging-channel-row"
      data-channel={c.id}
      className={`flex items-center gap-2 rounded-md px-2 py-1.5 text-[13px] cursor-pointer ${
        active ? 'bg-bg-hover text-text-strong' : c.unread ? 'text-text font-semibold hover:bg-bg-hover' : 'text-muted hover:bg-bg-hover hover:text-text'
      }`}
    >
      <ChannelIcon c={c} />
      <span className="truncate">{title}</span>
      {c.unread > 0 && <span className="ml-auto rounded-full bg-accent text-accent-fg px-1.5 text-[10.5px] font-semibold tabular-nums">{c.unread}</span>}
    </Clickable>
  )
}

function MessageText({ text }: { text: string }) {
  const { users } = useBotMessagingUsers()
  // The server's word edge (feed.mentions), as the picker's MENTION_QUERY: a chip
  // only where the Bot hears it, never for `ping@momo` or `x@momo.dev`.
  const parts = text.split(/((?<![A-Za-z0-9_@])@[a-z0-9_-]+)/gi)
  return (
    <div className="whitespace-pre-wrap [overflow-wrap:anywhere] text-[14px] leading-relaxed text-text">
      {parts.map((p, i) => (i % 2 === 1 && users[p.slice(1).toLowerCase()]
        ? <span key={i} className="rounded px-0.5 bg-accent-subtle text-accent font-medium" data-testid="bot-messaging-mention">{p}</span>
        : <span key={i}>{p}</span>))}
    </div>
  )
}

/** A system row in the reader's language, from what happened; its own text when
 *  the event is one this page does not know. */
export function systemLine(m: Msg, channel: string, name: (id: string) => string, t: (key: string, vars?: Record<string, unknown>) => string): string {
  const vars = { by: name(m.event?.by ?? ''), member: name(m.event?.member ?? ''), channel }
  switch (m.event?.type) {
    case 'channel.created': return t('pages.botMessaging.system_created', vars)
    case 'member.added': return t('pages.botMessaging.system_added', vars)
    case 'member.removed': return t('pages.botMessaging.system_removed', vars)
    default: return m.text
  }
}

/** A row holds at most two buttons (website AUTOSDE `max-two-buttons-per-row`): past
 *  two, the first stays and the rest go behind one "more" menu. */
function splitForRow<T>(items: T[]): [T[], T[]] {
  return items.length <= 2 ? [items, []] : [items.slice(0, 1), items.slice(1)]
}

function ReactionMenu({ label, trigger, items, onPick, disabled = false }: {
  label: string
  disabled?: boolean
  trigger: ReactNode
  items: { emoji: string; text: string }[]
  onPick: (emoji: string) => void
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Btn aria-label={label} title={label} disabled={disabled} className="border-transparent px-1.5 py-0 text-[12px]" data-testid="bot-messaging-reaction-more">
          {trigger}
        </Btn>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {items.map(({ emoji, text }) => (
          <DropdownMenuItem key={emoji} onSelect={() => onPick(emoji)}>
            <ReactionGlyph name={emoji} /><span>{text}</span>
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

function MessageRow({ m, channelId, run, onReacted }: { m: Msg; channelId: string; run: (p: Promise<unknown>) => void; onReacted?: (messageId: number, name: string, who: string, added: boolean) => void }) {
  const { t } = useTranslation()
  const { me, name, isBot } = useBotMessagingUsers()
  const actions = useBotMessagingActions()
  if (m.system) return <div className="py-1.5 text-center text-[12px] text-muted" data-testid="bot-messaging-system">{systemLine(m, channelId, name, t)}</div>
  const reacts = Object.entries(m.reacts).filter(([, users]) => users.length > 0)
  // Until the people read says who the reader is, a pick cannot tell an add from a
  // take-back, nor which name to show it under: the chips wait, and a pick does nothing.
  const toggle = (emoji: string) => {
    if (!me) return
    const mine = !!m.reacts[emoji]?.includes(me)
    run(actions.toggleReaction(channelId, m.id, emoji, mine).then(() => onReacted?.(m.id, emoji, me, !mine)))
  }
  const [shownReacts, moreReacts] = splitForRow(reacts)
  return (
    <div className="group relative flex gap-2.5 rounded-lg px-2 py-2 hover:bg-bg-hover/50" data-testid="bot-messaging-message">
      <Face id={m.by} size={34} />
      <div className="min-w-0 flex-1">
        <div className="flex items-baseline">
          <span className="text-[13.5px] font-semibold text-text-strong">{name(m.by)}</span>
          {isBot(m.by) && <BotTag />}
          <span className="ml-2 text-[11px] text-muted tabular-nums">{fmtTime(m.ts)}</span>
        </div>
        <MessageText text={m.text} />
        {reacts.length > 0 && (
          <div className="mt-1.5 flex flex-wrap gap-1.5">
            {shownReacts.map(([emoji, users]) => (
              <Btn
                key={emoji}
                aria-pressed={users.includes(me)}
                // The glyph is hidden from screen readers, so the name says which reaction.
                aria-label={`${reactionName(emoji, t)}, ${users.length}`}
                title={users.map(name).join(', ')}
                onClick={() => toggle(emoji)}
                disabled={!me}
                className={`rounded-full px-2 py-0 text-[12px] ${users.includes(me) ? 'border-accent bg-accent-subtle' : ''}`}
                data-testid="bot-messaging-reaction"
              >
                <ReactionGlyph name={emoji} /><span className="tabular-nums">{users.length}</span>
              </Btn>
            ))}
            {moreReacts.length > 0 && (
              <ReactionMenu
                label={t('pages.botMessaging.more_reactions')}
                trigger={t('pages.botMessaging.reactions_more', { n: moreReacts.length })}
                items={moreReacts.map(([emoji, users]) => ({ emoji, text: `${reactionName(emoji, t)} · ${users.length} · ${users.map(name).join(', ')}` }))}
                onPick={toggle}
                disabled={!me}
              />
            )}
          </div>
        )}
      </div>
      {/* Hidden by opacity, not display, so Tab still reaches the reactions. */}
      <div className="absolute right-2 -top-3 flex gap-0.5 rounded-md border border-border bg-bg-elevated p-0.5 opacity-0 pointer-events-none shadow-sm group-hover:opacity-100 group-hover:pointer-events-auto [@media(hover:none)]:opacity-100 [@media(hover:none)]:pointer-events-auto focus-within:opacity-100 focus-within:pointer-events-auto" data-testid="bot-messaging-message-actions">
        {/* One labelled picker, not bare icons: each reaction is named beside its glyph. */}
        <ReactionMenu
          label={t('pages.botMessaging.add_reaction')}
          trigger={<><SmilePlus className="lucide-inline" aria-hidden="true" /><span>{t('pages.botMessaging.add_reaction')}</span></>}
          items={QUICK_REACTIONS.map(emoji => ({ emoji, text: t('pages.botMessaging.react_quick', { emoji: reactionName(emoji, t) }) }))}
          onPick={toggle}
          disabled={!me}
        />
      </div>
    </div>
  )
}

/** An @ query ending at the caret, with the server's word edge
 *  (`feed.mentions`): no ASCII letter, digit, `_` or `@` before the `@`, so the
 *  picker never completes a mention the Bot would not hear. */
const MENTION_QUERY = /(?<![A-Za-z0-9_@])@([a-z0-9_-]*)$/i

function Composer({ c, bot }: { c: Channel; bot: string }) {
  const sendMode = useComposerSendMode()
  const spellCheck = useComposerSpellcheck()
  const { t } = useTranslation()
  const { me, name: userName, isBot } = useBotMessagingUsers()
  // A home channel names its own people (a teammate is in no user list).
  const name = (id: string) => channelName(c.names, id) ?? userName(id)
  const actions = useBotMessagingActions()
  // Kept outside this box (useBotMessaging's drafts), so a channel switch or Back,
  // which remounts the box, gives the unsent text back.
  const [text, setText] = useState(() => getBotMessagingDraft(c.id))
  const [query, setQuery] = useState<string | null>(null)
  const [sel, setSel] = useState(0)
  const listRef = useRef<HTMLDivElement>(null)
  // The highlighted match is kept in view as the arrow keys move it.
  useEffect(() => {
    listRef.current?.querySelector<HTMLElement>('[aria-selected="true"]')?.scrollIntoView?.({ block: 'nearest' })
  }, [sel, query])
  const [sending, setSending] = useState(false)
  // What the server said when it refused the last send (too long, for one), so
  // the owner knows what to change; '' when it gave no reason.
  const [refusal, setRefusal] = useState('')
  // Per channel, outside this box: a send that fails while the box is away still
  // shows its notice when the channel is back.
  const sendFailed = useBotMessagingSendFailed(c.id)
  const setSendFailed = (failed: boolean) => setBotMessagingSendFailed(c.id, failed)
  const ime = useImeGuard()
  // Each edit goes to the kept draft as it is made (also told to every error
  // notice, which then offers no hand-off that would lose it). Never from an
  // effect: a box mounted mid-send would write its empty first text over a failed
  // send's draft.
  const edit = (value: string) => { setText(value); setBotMessagingDraft(c.id, value) }
  // A failed send from a box since unmounted writes its text back to the kept
  // draft; the box on screen shows it.
  const kept = useBotMessagingDraft(c.id)
  useEffect(() => { setText(cur => (cur === kept ? cur : kept)) }, [kept])
  const ref = useRef<HTMLTextAreaElement>(null)
  // Where a picked mention puts the caret, applied once the new text is in the box.
  const caretAfter = useRef<number | null>(null)
  useEffect(() => {
    if (caretAfter.current === null) return
    ref.current?.setSelectionRange(caretAfter.current, caretAfter.current)
    caretAfter.current = null
  }, [text])
  const matches = useMemo(
    () => query === null ? [] : c.members.filter(id => id !== me && [name(id), id].some(s => s.toLowerCase().startsWith(query.toLowerCase()))),
    // `name` is rebuilt each render from the same users; the members and query decide.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [query, c.members, me],
  )
  const title = useTitle(c, bot)
  const target = c.homeOf || c.kind === 'dm' ? title : `#${c.name}`

  const readQuery = (value: string, caret: number) => {
    const m = value.slice(0, caret).match(MENTION_QUERY)
    setQuery(m ? m[1] : null)
    setSel(0)
  }
  const pick = (id: string) => {
    const el = ref.current
    const caret = el?.selectionStart ?? text.length
    // Only an @ query that ends at the caret is completed: the caret may have moved
    // since the list opened, and then there is nothing to replace.
    const at = text.slice(0, caret).match(MENTION_QUERY)
    if (!at) {
      setQuery(null)
      return
    }
    const start = caret - at[0].length
    // The whole @token is replaced, its part after the caret too, and one space
    // follows it unless one is already there.
    const end = caret + (text.slice(caret).match(/^[a-z0-9_-]*/i)?.[0].length ?? 0)
    const rest = text.slice(end)
    // The id, not the name: the server finds a mention by the Bot's id, and a
    // mentions-only Bot hears nothing else.
    const lead = `${text.slice(0, start)}@${id} `
    const next = `${lead}${rest.startsWith(' ') ? rest.slice(1) : rest}`
    edit(next)
    setQuery(null)
    // The caret goes right after the mention and its space, where typing continues.
    caretAfter.current = lead.length
    el?.focus()
  }
  // The text leaves the box (and the kept draft) as the send starts, so a box
  // reopened mid-send never offers it again; a failed send puts it back, ahead
  // of anything typed meanwhile, to retry.
  const send = async () => {
    // Posted as typed: an indented first line stays a code block. Only the
    // blank check trims, and trailing blank lines are left out.
    if (!text.trim() || sending) return
    const v = text.trimEnd()
    const sent = text
    setSending(true)
    setSendFailed(false)
    setRefusal('')
    setText('')
    setBotMessagingDraft(c.id, '')
    setQuery(null)
    try {
      await actions.post(c.id, v)
    } catch (e) {
      setRefusal(e instanceof ApiError && e.status === 400 ? e.message : '')
      const now = getBotMessagingDraft(c.id)
      const back = now.trim() ? `${sent}\n${now}` : sent
      // Both: the store for a box since remounted, the state for this one.
      edit(back)
      setSendFailed(true)
    } finally {
      setSending(false)
    }
  }

  return (
    <div className="relative border-t border-border px-4 py-3">
      {/* No hand-off: the unsent message is still in the box below. */}
      <ErrorNotice
        variant="inline"
        title={sendFailed && refusal ? t('pages.botMessaging.send_failed') : undefined}
        message={sendFailed ? refusal || t('pages.botMessaging.send_failed') : null}
        className="mb-2"
        testId="bot-messaging-send-error"
      />
      {matches.length > 0 && (
        // Capped and scrolling, so on a short screen (a phone with its keyboard
        // open) every match stays reachable above the composer.
        <div ref={listRef} role="listbox" aria-label={t('pages.botMessaging.members')} className="absolute bottom-full left-4 mb-1 min-w-[240px] max-h-[min(240px,40vh)] overflow-y-auto overscroll-contain rounded-lg border border-border bg-bg-elevated shadow-lg" data-testid="bot-messaging-autocomplete">
          {matches.map((id, k) => (
            <Clickable
              key={id}
              aria-selected={k === sel}
              onMouseDown={e => e.preventDefault()}
              onClick={() => pick(id)}
              className={`flex items-center gap-2 px-2.5 py-1.5 text-[13px] cursor-pointer ${k === sel ? 'bg-bg-hover' : 'hover:bg-bg-hover'}`}
            >
              <Face id={id} size={22} />
              <span>{name(id)}</span>
              {isBot(id) && <BotTag />}
            </Clickable>
          ))}
        </div>
      )}
      <div className="flex items-end gap-2 rounded-xl border border-border bg-bg-elevated px-3 py-2 focus-within:border-border-strong">
        <textarea
          ref={ref}
          rows={2}
          value={text}
          aria-label={t('pages.botMessaging.composer_placeholder', { target })}
          placeholder={t('pages.botMessaging.composer_placeholder', { target })}
          // mc-message-font-text: the reader's message size where a host sets it
          // (a Bot's home stream), else the 14px default.
          className="flex-1 resize-none bg-transparent mc-message-font-text text-text outline-none placeholder:text-muted"
          spellCheck={spellCheck}
          data-testid="bot-messaging-input"
          {...ime.bindComposition<HTMLTextAreaElement>()}
          onChange={e => { edit(e.target.value); readQuery(e.target.value, e.target.selectionStart) }}
          // A caret moved by a key or a click asks the list again.
          onSelect={e => readQuery(e.currentTarget.value, e.currentTarget.selectionStart)}
          onKeyDown={e => {
            if (matches.length > 0) {
              // An arrow that moves an IME's candidate list is the IME's, not the picker's.
              if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                if (ime.claimKey(e)) {
                  e.preventDefault()
                  setSel(v => (v + (e.key === 'ArrowDown' ? 1 : matches.length - 1)) % matches.length)
                }
                return
              }
              // An Enter that commits an IME candidate is the IME's, not a pick.
              // The list can shrink under the highlight (a Bot removed meanwhile):
              // the pick is always a current option.
              const current = matches[Math.min(sel, matches.length - 1)]
              if (e.key === 'Enter') { if (ime.claimEnter(e)) pick(current); return }
              if (e.key === 'Tab') { if (ime.claimKey(e)) { e.preventDefault(); pick(current) } return }
              if (e.key === 'Escape') { if (ime.claimKey(e)) setQuery(null); return }
            }
            // Nor a send: an IME commit Enter would post a half-typed message.
            // The reader's send key (Settings > Chat; Return is a new line on a
            // phone): with Ctrl/Cmd+Enter chosen, a plain Return is a new line;
            // with Ctrl/Cmd+Enter as the new-line key, it adds one and never sends.
            if (sendMode === 'enter-ctrl-newline' && e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
              // An Enter that commits an IME candidate is the IME's.
              if (!ime.claimEnter(e)) return
              const box = e.currentTarget
              const at = box.selectionStart
              const next = box.value.slice(0, at) + '\n' + box.value.slice(box.selectionEnd)
              edit(next)
              requestAnimationFrame(() => { box.selectionStart = box.selectionEnd = at + 1 })
              return
            }
            const sendKey = sendMode !== 'ctrl-enter' || e.ctrlKey || e.metaKey
            if (e.key === 'Enter' && !e.shiftKey && sendKey) { if (ime.claimEnter(e)) void send() }
          }}
        />
        <SendBtn onClick={() => void send()} disabled={!text.trim() || sending}>{t('pages.botMessaging.send')}</SendBtn>
      </div>
    </div>
  )
}

function InfoRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-2 py-0.5 text-[12.5px]">
      <span className="text-muted">{label}</span>
      <span className="text-text text-right">{children}</span>
    </div>
  )
}

/** This channel's delivery: its own sessions' latest delay and error. A server that
 *  is down shows the server's error, since it stops every channel alike. */
function channelDelivery(status: BotMessagingStatus | undefined, channelId: string): { ms: number | null; error: string | null } {
  if (!status) return { ms: null, error: null }
  if (!status.connected) return { ms: null, error: status.lastError }
  const rows = (status.sessions ?? []).filter(s => s.channel === channelId)
  const latest = rows.filter(s => s.lastDeliveryAt != null).sort((a, b) => (b.lastDeliveryAt ?? 0) - (a.lastDeliveryAt ?? 0))[0]
  return { ms: latest?.lastDeliveryMs ?? null, error: rows.find(s => s.lastError)?.lastError ?? null }
}

export function InfoPanel({ channelId, className = '', onClose }: { channelId: string; bot: string; className?: string; onClose?: () => void }) {
  const { t } = useTranslation()
  const c = useConversation(channelId)
  const status = useBotMessagingStatus()
  const statusFailed = useBotMessagingStatusFailed()
  const delivery = channelDelivery(status, channelId)
  // No hand-off while a channel holds unsent text: leaving the page would lose it.
  const draftHeld = useBotMessagingDraftHeld()
  const { me, users, name, isBot } = useBotMessagingUsers()
  const actions = useBotMessagingActions()
  const action = useAction()
  const [adding, setAdding] = useState(false)
  // Through the page's Escape stack, so an open menu or dialog above it takes Escape first.
  useEscapeLayer(!!onClose, () => { onClose?.() })
  if (!c) return null
  const candidates = Object.keys(users).filter(id => !c.members.includes(id))
  return (
    <aside className={`flex flex-col gap-3 overflow-y-auto p-3 ${className}`} aria-label={t('pages.botMessaging.details')} data-testid="bot-messaging-info">
      <ErrorNotice variant="inline" askAgent={!draftHeld} message={action.failed ? t('pages.botMessaging.action_failed') : null} testId="bot-messaging-info-error" />
      {onClose && (
        <div className="-mx-3 -mt-3 mb-1 flex h-[61px] shrink-0 items-center justify-between border-b border-border px-3">
          <span className="text-[13.5px] font-semibold text-text-strong">{t('pages.botMessaging.details')}</span>
          <Btn aria-label={t('components.modal.close')} onClick={onClose} className="border-transparent px-1.5" data-testid="bot-messaging-info-close">
            <X className="lucide-inline" aria-hidden="true" />
          </Btn>
        </div>
      )}
      <PanelSectionHeader label={t('pages.botMessaging.members')} count={c.members.length} />
      <ul className="flex flex-col gap-1">
        {c.members.map(id => (
          <li key={id} className="group flex items-center gap-2 text-[13px]">
            <Face id={id} size={22} />
            <span className="truncate">{name(id)}</span>
            {isBot(id) && <BotTag />}
            {/* Each Bot's listen mode on its own row, so any Bot here can be set
                from this drawer, not only the one whose chat it was opened from.
                A home channel's members and listen mode are fixed: no controls. */}
            {isBot(id) && c.kind === 'channel' && !c.homeOf ? (
              <NativeSelect
                aria-label={`${name(id)}: ${t('pages.botMessaging.listens_to')}`}
                value={c.listen[id] === 'mentions' ? 'mentions' : 'all'}
                onChange={e => action.run(actions.setListenMode(c.id, id, e.target.value as ListenMode))}
                wrapperStyle={{ marginLeft: 'auto' }}
                data-testid="bot-messaging-member-listen"
              >
                <NativeSelectOption value="all">{t('pages.botMessaging.listen_all')}</NativeSelectOption>
                <NativeSelectOption value="mentions">{t('pages.botMessaging.listen_mentions')}</NativeSelectOption>
              </NativeSelect>
            ) : (
              <span className="ml-auto text-[11px] text-muted">
                {id === me ? t('pages.botMessaging.member_you')
                  : isBot(id) ? t(c.listen[id] === 'mentions' ? 'pages.botMessaging.member_mentions' : 'pages.botMessaging.member_watching')
                    : ''}
              </span>
            )}
            {/* No remove until the user list says who the owner is (`me` is ''
                before it loads): the owner's own row never gets one. */}
            {c.kind === 'channel' && !c.homeOf && !!me && id !== me && (
              <Btn
                aria-label={t('pages.botMessaging.remove_member', { name: name(id) })}
                title={t('pages.botMessaging.remove_member', { name: name(id) })}
                className="border-transparent px-1 py-0 opacity-0 group-hover:opacity-100 [@media(hover:none)]:opacity-100 focus-visible:opacity-100"
                onClick={() => action.run(actions.removeMember(c.id, id))}
                data-testid="bot-messaging-remove-member"
              >
                <X className="lucide-inline" aria-hidden="true" />
              </Btn>
            )}
          </li>
        ))}
      </ul>
      {c.kind === 'channel' && !c.homeOf && (
        <div className="flex flex-col gap-1">
          <Btn onClick={() => setAdding(v => !v)} aria-expanded={adding} className="justify-center">
            <Plus className="lucide-inline" aria-hidden="true" />{t('pages.botMessaging.add_member')}
          </Btn>
          {adding && candidates.map(id => (
            <Clickable key={id} onClick={() => { action.run(actions.addMember(c.id, id)); setAdding(false) }} className="flex items-center gap-2 rounded-md px-2 py-1 text-[13px] cursor-pointer hover:bg-bg-hover">
              <Face id={id} size={20} />{name(id)}{isBot(id) && <BotTag />}
            </Clickable>
          ))}
        </div>
      )}
      <ErrorNotice variant="inline" askAgent={!draftHeld} message={statusFailed ? t('pages.botMessaging.status_failed') : null} testId="bot-messaging-status-error" />
      {status && (
        <details className="mt-1" data-testid="bot-messaging-delivery">
          <summary className="cursor-pointer text-[12px] font-medium text-muted">{t('pages.botMessaging.delivery')}</summary>
        <div className="rounded-lg border border-border bg-bg-elevated p-2.5" data-testid="bot-messaging-status">
          {delivery.error
            ? <ErrorNotice variant="inline" askAgent={!draftHeld} title={t('pages.botMessaging.last_error')} message={delivery.error} className="my-1" testId="bot-messaging-delivery-error" />
            : <InfoRow label={t('pages.botMessaging.last_error')}>{t('pages.botMessaging.none')}</InfoRow>}
          <div className={`mt-1.5 flex items-center gap-1.5 text-[11.5px] ${status.connected ? 'text-ok-text' : 'text-danger-text'}`}>
            <span className={`h-2 w-2 rounded-full ${status.connected ? 'bg-ok' : 'bg-danger'}`} aria-hidden="true" />
            {/* No delay to show until a first delivery: never a made-up 0 ms. */}
            {!status.connected ? t('pages.botMessaging.disconnected') : delivery.ms == null ? t('pages.botMessaging.connected_idle') : t('pages.botMessaging.connected', { ms: delivery.ms })}
          </div>
        </div>
        </details>
      )}
    </aside>
  )
}

/** The messages and composer of one channel or DM. */
const NO_SHOWN: ReadonlySet<number> = new Set()
const NO_INDICES: readonly number[] = []

export function Conversation({ channelId, bot, onToggleInfo, infoOpen, covered, headerLead, home }: {
  channelId: string
  bot: string
  /** A Bot's home channel on its own page: no header (the page has one), and
   *  *aboveComposer* (the status line). */
  home?: HomeParts
  onToggleInfo?: () => void
  infoOpen?: boolean
  /** Something else lies over the pane (the phone roster drawer): no read marks. */
  covered?: boolean
  headerLead?: ReactNode
}) {
  const { t } = useTranslation()
  const c = useConversation(channelId)
  const { me } = useBotMessagingUsers()
  const history = useMessages(channelId)
  const paging = useTimeline(channelId, history.data)
  const msgs = paging.rows
  const { markRead } = useBotMessagingActions()
  const [markFailed, setMarkFailed] = useState(false)
  const draftHeld = useBotMessagingDraftHeld()
  const unread = c?.unread ?? 0
  // The rows the scroll pane has shown (ConversationBody reports each view): a
  // page loaded above, a row still below the fold, or rows a jump skipped are not
  // among them.
  const [reached, setReached] = useState<{ ch: string; shown: ReadonlySet<number> }>({ ch: channelId, shown: new Set() })
  const shown = reached.ch === channelId ? reached.shown : NO_SHOWN
  const onReached = useCallback((ids: number[]) => {
    setReached(r => {
      const base = r.ch === channelId ? r.shown : NO_SHOWN
      if (ids.every(id => base.has(id))) return r.ch === channelId ? r : { ch: channelId, shown: base }
      return { ch: channelId, shown: new Set([...base, ...ids]) }
    })
  }, [channelId])
  // One try per message shown: a refused mark is not sent again until a newer
  // message shows, so a mark the server keeps refusing cannot loop.
  const tried = useRef('')
  const isMember = !!c && c.members.includes(me)
  // The unread messages are the newest ones by others. Each row says whether it is
  // unread as of the read that returned it (`Msg.unread`), so the rows shown and
  // which of them are unread come from one read. The channel list's count is an
  // earlier read: a reply that landed since is in the rows and not in the count,
  // and a run cut by that count leaves out the oldest unread reply (#56006).
  const others = msgs.filter(m => !m.system && m.by !== me)
  // The run ends at the newest row that is read: a row above it kept from an
  // earlier read may still say unread.
  let firstUnread = others.length
  while (firstUnread > 0 && others[firstUnread - 1].unread) firstUnread -= 1
  // A row by others with no `unread` came from a server older than this page: the
  // list's count stands in, for every row, until each one loaded carries it.
  const rowsSayUnread = others.every(m => m.unread !== undefined)
  const unreadRows = rowsSayUnread ? others.slice(firstUnread) : unread > 0 ? others.slice(-unread) : []
  // When the run reaches the oldest row loaded (or the count is past the rows
  // loaded) and older pages are left, some unread ones were never shown, and a
  // mark through the newest would clear them too. No mark until they are loaded.
  // shortcut: when the read mark sits right above the oldest row loaded, the page
  // above is asked for though it holds nothing unread; send the mark's own id
  // with the rows if that one extra "Show older" matters.
  const unreadHidden = paging.hasOlder && (rowsSayUnread ? unreadRows.length > 0 && firstUnread === 0 : unread > others.length)
  // A mark is a cursor that reads everything at or below it, so it goes only
  // through the unbroken run of unread messages, oldest first, the pane has shown.
  let shownThrough = 0
  for (const m of unreadRows) {
    if (!shown.has(m.id)) break
    shownThrough = m.id
  }
  useEffect(() => {
    const key = `${channelId}:${shownThrough}`
    if (isMember && !unreadHidden && history.isSuccess && shownThrough > 0 && tried.current !== key) {
      tried.current = key
      markRead(channelId, shownThrough).then(() => setMarkFailed(false), () => setMarkFailed(true))
    }
  }, [channelId, isMember, unreadHidden, history.isSuccess, shownThrough]) // eslint-disable-line react-hooks/exhaustive-deps
  if (!c) return null
  return (
    <ConversationBody
      c={c}
      msgs={msgs}
      onReacted={paging.reacted}
      bot={bot}
      earlier={{ hasMore: paging.hasOlder, loading: paging.loading, failed: paging.failed, onLoad: () => void paging.loadOlder() }}
      older={loadByHand => paging.hasOlder && (
        // The transcript's earlier bar (`EARLIER_BAR_SELECTOR`): the older-history
        // walk pages only while it is on screen, and a press on it is not a climb.
        <div className="mb-2 flex flex-col items-center gap-1" data-testid="load-earlier-messages">
          <Btn onClick={loadByHand} disabled={paging.loading} data-testid="bot-messaging-show-older">
            {t(unreadHidden ? 'pages.botMessaging.show_older_unread' : 'pages.botMessaging.show_older')}
          </Btn>
          <ErrorNotice variant="inline" askAgent={!draftHeld} message={paging.failed ? t('pages.botMessaging.read_failed') : null} testId="bot-messaging-older-error" />
        </div>
      )}
      onToggleInfo={onToggleInfo}
      infoOpen={infoOpen}
      covered={covered}
      headerLead={headerLead}
      home={home}
      onReached={onReached}
      notice={<ErrorNotice variant="inline" askAgent={!draftHeld} message={markFailed ? t('pages.botMessaging.mark_read_failed') : null} className="mx-4 mt-2" testId="bot-messaging-mark-read-error" />}
      noticeShown={markFailed}
    />
  )
}

export interface HomeParts {
  /** The page's floating header lies over the pane's top: the rows start below it. */
  topInset: number
  /** Over the composer: the Bot's live status line. */
  aboveComposer?: ReactNode
  /** Under the last row, given the rows drawn. */
  belowRows?: (msgs: readonly Msg[]) => ReactNode
}

function ConversationBody({ c, msgs, bot, onToggleInfo, infoOpen, covered, headerLead, notice, noticeShown = false, onReached, earlier, onReacted, older, home }: {
  c: Channel
  onReacted?: (messageId: number, name: string, who: string, added: boolean) => void
  home?: HomeParts
  covered?: boolean
  msgs: Msg[]
  bot: string
  /** Above the first row: the control that loads the page above it. */
  /** The earlier bar, given the load its press makes (the walk's own, so a press
   *  ends any walk a gesture started). */
  older?: (loadByHand: () => void) => ReactNode
  onToggleInfo?: () => void
  infoOpen?: boolean
  headerLead?: ReactNode
  notice?: ReactNode
  /** *notice* says something now. */
  noticeShown?: boolean
  /** Told the ids of the message rows the scroll pane shows now. */
  onReached?: (ids: number[]) => void
  /** The pages above: the transcript's older-history walk (`useEarlierHistoryWalk`)
   *  loads them as the reader climbs to the top. A failed page waits for the bar. */
  earlier?: EarlierWalkSource
}) {
  const { t } = useTranslation()
  const title = useTitle(c, bot)
  const readError = useBotMessagingReadError(c.id)
  // No hand-off while the message box holds unsent text: leaving would lose it.
  const draftHeld = useBotMessagingDraftHeld()
  const action = useAction()
  const insetNotices = !!home && (!!readError || action.failed || noticeShown)
  const pane = useRef<HTMLDivElement>(null)
  // The New channel dialog lies over the pane too, so nothing counts as shown under it.
  const { newOpen } = useBotMessagingView()
  // Whether messages sit below the pane's view: a pill says so and goes there.
  const [below, setBelow] = useState(false)
  // The newest message row the pane has shown whole: at the bottom, the newest of
  // all; else the last row whose bottom edge is inside the view.
  const report = useCallback(() => {
    const el = pane.current
    const real = msgs.filter(m => !m.system)
    // The details drawer lies over the pane (all of it on a phone): nothing under
    // it counts as shown. Closing it reports again.
    if (!el || !onReached || real.length === 0 || infoOpen || newOpen || covered) return
    // A hidden tab shows nothing: a reply a refresh brings in there is not read.
    // Coming back reports again (the listener below).
    if (document.visibilityState === 'hidden') return
    const bottom = el.scrollTop + el.clientHeight
    const atBottom = bottom >= el.scrollHeight - 8
    setBelow(!atBottom)
    // Every row shows when they all fit; else a row whose end is in the view (a
    // row taller than the pane counts once its end has been seen).
    const fits = el.scrollHeight <= el.clientHeight
    const ids: number[] = []
    // A home channel's top edge is the page's floating header: a row that ends
    // under it is not in view.
    // The header lies over the pane's top unless the notices above took its place.
    const top = el.scrollTop + (!insetNotices ? (home?.topInset ?? 0) : 0)
    el.querySelectorAll<HTMLElement>('[data-msg-id]').forEach(row => {
      const end = row.offsetTop + row.offsetHeight
      // At the end, the 8px slack that counts as the end counts for the last row too.
      if (fits || (end > top && end <= bottom + (atBottom ? 8 : 0))) ids.push(Number(row.dataset.msgId))
    })
    // Seen rows come from what is in view alone: at the end, join and leave rows
    // can fill the view while the last message stays above it.
    if (ids.length > 0) onReached(ids)
  }, [msgs, onReached, infoOpen, newOpen, covered, home?.topInset, insetNotices])
  useEffect(() => { report() }, [report])
  useEffect(() => {
    document.addEventListener('visibilitychange', report)
    return () => document.removeEventListener('visibilitychange', report)
  }, [report])
  // A home channel draws as the Bot's chat (BotHomeRows): a team chat, more
  // than one person in it, names each left-side run's author.
  const { isBot } = useBotMessagingUsers()
  // People are every member that is not a Bot: a teammate is in no user list.
  const team = !!home && c.members.filter(id => !isBot(id)).length > 1
  // A home channel draws no system rows: the gateway makes it with the Bot and
  // everyone with Crew access is in it, so "created #home-momo" and a member
  // line say nothing a reader of the Bot's page needs.
  const homeMsgs = useMemo(() => (home ? msgs.filter(m => !m.system) : []), [home, msgs])
  const chatRows = useMemo(() => asChatRows(homeMsgs, bot), [homeMsgs, bot])
  // A home channel reads as the Bot chat, which opens at the newest message
  // and follows new ones while the reader is at the end.
  const following = useRef(true)
  const newest = msgs.length ? msgs[msgs.length - 1].id : 0
  useLayoutEffect(() => {
    const el = pane.current
    if (!home || !el || !following.current) return
    el.scrollTop = el.scrollHeight
  }, [home, newest])
  // A line drawn under the rows (`belowRows`) adds no message: at the end, the
  // pane keeps the end in view as it grows.
  const rowsRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const el = pane.current
    const rows = rowsRef.current
    if (!home || !el || !rows || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(() => { if (following.current) el.scrollTop = el.scrollHeight })
    observer.observe(rows)
    return () => observer.disconnect()
  }, [home])
  // When a page lands above, the rows in view stay where they were: the first row
  // in view is found again and put back at the same offset, so a reply that lands
  // below in the same render moves nothing.
  const oldest = msgs.length ? msgs[0].id : 0
  const prevOldest = useRef({ ch: c.id, id: oldest })
  const anchor = useRef<{ id: string; offset: number } | null>(null)
  // Read while the pane still holds the rows before this render: the row a
  // commit that adds rows above has to keep in place.
  if (pane.current && c.id === prevOldest.current.ch && oldest !== prevOldest.current.id) {
    const el = pane.current
    const top = el.getBoundingClientRect().top
    // Every row drawn, join and leave lines too (`data-row-id`; `data-msg-id` is
    // the messages alone, for read marks): a page of only those still has a place.
    const first = [...el.querySelectorAll<HTMLElement>('[data-row-id]')].find(row => row.getBoundingClientRect().bottom > top)
    anchor.current = first?.dataset.rowId ? { id: first.dataset.rowId, offset: first.getBoundingClientRect().top - top } : null
  }
  useLayoutEffect(() => {
    const el = pane.current
    const before = prevOldest.current
    const held = anchor.current
    prevOldest.current = { ch: c.id, id: oldest }
    anchor.current = null
    // Another channel opens where it opens: the old one's place is not carried over.
    if (!el || !held || before.ch !== c.id || !before.id || !oldest || oldest >= before.id) return
    const row = el.querySelector<HTMLElement>(`[data-row-id="${held.id}"]`)
    if (!row) return
    el.scrollTop += row.getBoundingClientRect().top - el.getBoundingClientRect().top - held.offset
  }, [c.id, oldest])
  // The pages above load as the reader climbs to the top, by the walk every
  // transcript host uses: real input only, near the top with the earlier bar in
  // view, a bounded run of pages per gesture, and a short pane filled once.
  const { loadEarlierByHand } = useEarlierHistoryWalk({
    scrollerRef: pane,
    sessionId: c.id,
    earlier,
    // Read off the pane now: a channel opens at its top with no scroll event yet,
    // and a wheel against that edge fires none.
    getFollow: () => { const el = pane.current; return !!el && el.scrollTop + el.clientHeight >= el.scrollHeight - 8 },
    // Not virtualized: every row is mounted and has its real height.
    getMountedIndices: () => NO_INDICES,
    farmIsMeasured: () => true,
    itemCount: msgs.length,
  })
  const onPaneScroll = () => {
    const el = pane.current
    if (el) following.current = el.scrollTop + el.clientHeight >= el.scrollHeight - 8
    report()
  }
  const toBottom = () => {
    const el = pane.current
    if (el) el.scrollTop = el.scrollHeight
    report()
  }
  return (
    <section className="flex min-h-0 min-w-0 flex-1 flex-col" aria-label={title} data-testid="bot-messaging-conversation">
      {!home && (
      <header className="flex items-center gap-2 border-b border-border pl-rail-offset-4 pr-rail-offset-4 py-2.5" data-testid="bot-messaging-conversation-header">
        {headerLead}
        {/* min-w-0 + truncate: a long channel name must not push the header's buttons off a phone. */}
        <span className="flex min-w-0 items-center gap-1.5 text-[15px] font-semibold text-text-strong"><ChannelIcon c={c} /><span className="truncate">{title}</span></span>
        <span className="truncate text-[12.5px] text-muted">{c.topic ?? (c.kind === 'dm' ? t('pages.botMessaging.dm_topic') : '')}</span>
        <span className="ml-auto" />
        {onToggleInfo && (
          <Btn aria-label={t('pages.botMessaging.details')} aria-pressed={!!infoOpen} onClick={onToggleInfo} className="shrink-0 px-1.5">
            <Info className="lucide-inline" aria-hidden="true" />
          </Btn>
        )}
      </header>
      )}
      {/* A home channel's notices start below the page's floating header, which
          then lies over them instead of the rows; with none, the rows pay for it. */}
      <div style={insetNotices ? { paddingTop: home.topInset } : undefined} data-testid="bot-messaging-notices">
      {/* The gateway's reason under the generic line, with its report for the hand-off. */}
      <ErrorNotice
        variant="inline"
        askAgent={!draftHeld}
        title={readError?.message ? t('pages.botMessaging.read_failed') : undefined}
        message={readError ? readError.message || t('pages.botMessaging.read_failed') : null}
        report={readError ? reportForError(readError) : undefined}
        className="mx-4 mt-2"
        testId="bot-messaging-read-error"
      />
      <ErrorNotice variant="inline" askAgent={!draftHeld} message={action.failed ? t('pages.botMessaging.action_failed') : null} className="mx-4 mt-2" testId="bot-messaging-action-error" />
      {notice}
      </div>
      {/* relative: each row's offsetTop is measured from this pane. */}
      <div className="relative flex min-h-0 flex-1 flex-col">
        {/* A home stream's rows dissolve under the page's floating header: the
            band under the header card is the page's own colour, and the fade
            (ChatPane's EdgeFade, 24px) starts below the card, so no row prints
            through it on a narrow window. With no header over it, the plain fade. */}
        {home && (
          <div className="relative z-[1]">
            {home.topInset > 0 && !insetNotices ? (
              <div aria-hidden className="pointer-events-none absolute inset-x-0 top-0" style={{ height: home.topInset + 24, background: `linear-gradient(to bottom, var(--bg) ${home.topInset}px, transparent)` }} data-testid="bot-home-top-fade" />
            ) : <EdgeFade side="top" />}
          </div>
        )}
        <div ref={pane} onScroll={onPaneScroll} className="relative min-h-0 flex-1 overflow-y-auto px-3 py-3" style={home ? { paddingTop: insetNotices ? 12 : home.topInset + 12 } : undefined} aria-live="polite" data-testid="bot-messaging-messages">
          {older?.(loadEarlierByHand)}
          {home ? (
            // The chat's reading measure, as the Bot chat's transcript keeps it.
            <div ref={rowsRef} className="mx-auto w-full px-4" style={{ maxWidth: 'var(--mc-content-width, 900px)' }} data-testid="bot-home-rows">
              {homeMsgs.map((m, i) => (
                <div key={m.id} data-msg-id={m.id} data-row-id={m.id}>
                  <HomeRow msgs={homeMsgs} rows={chatRows} index={i} bot={bot} team={team} names={c.names} />
                </div>
              ))}
              {home.belowRows?.(homeMsgs)}
            </div>
          ) : msgs.map(m => (
            <div key={m.id} data-msg-id={m.system ? undefined : m.id} data-row-id={m.id}>
              <MessageRow m={m} channelId={c.id} run={action.run} onReacted={onReacted} />
            </div>
          ))}
        </div>
        {below && !home && (
          <Btn onClick={toBottom} className="absolute bottom-2 left-1/2 -translate-x-1/2 rounded-full shadow-md" data-testid="bot-messaging-new-below">
            {t('pages.botMessaging.new_below')}
          </Btn>
        )}
      </div>
      {home ? (
        // The Bot chat's composer column, centred under its messages.
        <div className="mx-auto w-full" style={{ maxWidth: 'var(--mc-input-width, 900px)' }} data-testid="bot-home-composer-column">
          {/* In its own row above the composer, never over the newest row. */}
          {below && (
            <div className="flex justify-center pt-2">
              <Btn onClick={toBottom} className="rounded-full shadow-md" data-testid="bot-messaging-new-below">
                {t('pages.botMessaging.new_below')}
              </Btn>
            </div>
          )}
          {home.aboveComposer}
          <Composer key={c.id} c={c} bot={bot} />
        </div>
      ) : <Composer key={c.id} c={c} bot={bot} />}
    </section>
  )
}

export function NewChannelDialog({ bot }: { bot: string | null }) {
  const { t } = useTranslation()
  const { newOpen } = useBotMessagingView()
  const { me, users, name: nameOf, loaded, error: usersError } = useBotMessagingUsers()
  const actions = useBotMessagingActions()
  const [name, setName] = useState('')
  const [picked, setPicked] = useState<string[]>([])
  const [priv, setPriv] = useState(false)
  // Why the last create failed: the name was taken, or anything else.
  const [error, setError] = useState<'name_taken' | 'bad_name' | 'failed' | null>(null)
  const fixed = [me, ...(bot ? [bot] : [])]
  // Each submit and each close takes a new number: a create that answers after
  // its dialog was closed (and maybe refilled) touches nothing.
  const attempt = useRef(0)
  // Create is off while a request is out: a second click would make the name
  // taken by the first and show an error for a channel that was made.
  const [creating, setCreating] = useState(false)
  const close = () => { attempt.current += 1; botMessagingView.setNewOpen(false); setName(''); setPicked([]); setPriv(false); setError(null) }
  const toggle = (id: string) => setPicked(p => p.includes(id) ? p.filter(x => x !== id) : [...p, id])
  const create = async () => {
    if (creating) return
    const mine = ++attempt.current
    setCreating(true)
    try {
      // The owner is shown ticked but not sent: the server adds the owner itself,
      // and `me` is '' until the user list loads.
      const members = [...fixed, ...picked].filter(id => id && id !== me)
      const c = await actions.createChannel({ name, members, private: priv })
      if (attempt.current !== mine) return
      close()
      botMessagingView.openChannel(c.id)
    } catch (e) {
      if (attempt.current !== mine) return
      // `createChannel` names a refused name `name_taken` or `bad_name`: each says what to change.
      setError(e instanceof Error && (e.message === 'name_taken' || e.message === 'bad_name') ? e.message : 'failed')
    } finally {
      setCreating(false)
    }
  }
  // A picker label is never bare: under it go the choices, and a line saying
  // they are loading or that there is no one to add. The members already in
  // (the owner, the Bot this opened from) show ticked but are not choices.
  const pickRow = (kind: 'bot' | 'person') => {
    const choices = Object.entries(users).filter(([, w]) => w.kind === kind)
    const empty = !loaded || !choices.some(([id]) => !fixed.includes(id))
    // "No bots yet." only when there are none; beside a member already in, "Nobody else to add."
    const line = !loaded ? t('pages.botMessaging.new_loading') : kind === 'bot' && choices.length === 0 ? t('pages.botMessaging.new_no_bots') : t('pages.botMessaging.new_no_people')
    return (
      <div className="flex flex-wrap gap-1.5">
        {choices.map(([id]) => {
          const locked = fixed.includes(id)
          return (
            <label key={id} className={`flex items-center gap-1.5 rounded-md border border-border bg-bg-elevated px-2 py-1 text-[13px] ${locked ? 'opacity-70' : 'cursor-pointer'}`}>
              <Checkbox checked={locked || picked.includes(id)} disabled={locked} onChange={() => toggle(id)} />
              <Face id={id} size={18} />{nameOf(id)}
            </label>
          )
        })}
        {empty && <span className="self-center text-[12.5px] text-muted" data-testid={`bot-messaging-new-${kind}-empty`}>{line}</span>}
      </div>
    )
  }
  return (
    <Modal
      open={newOpen}
      onClose={close}
      title={t('pages.botMessaging.new_channel')}
      maxWidth={460}
      guardAccidentalDismiss={name.length > 0}
      footer={(
        <div className="flex justify-end gap-2">
          <Btn onClick={close}>{t('pages.botMessaging.cancel')}</Btn>
          <Btn primary disabled={!name.trim() || creating || !loaded} onClick={() => void create()} data-testid="bot-messaging-create">
            {t('pages.botMessaging.create')}
          </Btn>
        </div>
      )}
    >
      <div className="flex flex-col gap-3" data-testid="bot-messaging-new-dialog">
        <label className="flex flex-col gap-1 text-[12.5px] text-muted">
          {t('pages.botMessaging.new_name')}
          <Input value={name} onChange={e => { setName(e.target.value); setError(null) }} placeholder={t('pages.botMessaging.new_name_placeholder')} autoFocus />
        </label>
        {/* No hand-off: the half-filled dialog would be lost. */}
        <ErrorNotice
          variant="inline"
          message={error === 'name_taken' ? t('pages.botMessaging.new_name_taken') : error === 'bad_name' ? t('pages.botMessaging.new_name_bad') : error === 'failed' ? t('pages.botMessaging.create_failed') : null}
          testId="bot-messaging-create-error"
        />
        {usersError && (
          // No hand-off: the half-filled dialog would be lost.
          <ErrorNotice
            title={t('pages.botMessaging.new_users_failed')}
            message={usersError.message || t('pages.botMessaging.new_users_failed')}
            report={reportForError(usersError)}
            testId="bot-messaging-new-users-error"
          />
        )}
        {/* A failed refresh keeps the list it had, so what is picked stays in view;
            with no list there is nothing to pick. */}
        {usersError && !loaded ? null : (
          <>
            <div className="flex flex-col gap-1 text-[12.5px] text-muted">{t('pages.botMessaging.new_bots')}{pickRow('bot')}</div>
            <div className="flex flex-col gap-1 text-[12.5px] text-muted">{t('pages.botMessaging.new_people')}{pickRow('person')}</div>
          </>
        )}
        <label className="flex items-center gap-2 text-[13px] text-text">
          <Checkbox checked={priv} onChange={e => setPriv(e.target.checked)} />
          <Lock className="lucide-inline" aria-hidden="true" />{t('pages.botMessaging.new_private')}
        </label>
      </div>
    </Modal>
  )
}

/** The conversation at full width; its details are a drawer behind the header's
 *  (i) button, closed by default. */
export function ChannelPane({ bot, channelId, headerLead, covered = false }: { bot: string; channelId: string; headerLead?: ReactNode; covered?: boolean }) {
  const [infoOpen, setInfoOpen] = useState(false)
  useEffect(() => { setInfoOpen(false) }, [channelId])
  return (
    <div className="relative flex min-h-0 min-w-0 flex-1">
      {/* Under the open drawer (all of it on a phone) the conversation is inert, so
          Tab cannot land on a control the drawer hides; Escape or Close returns. */}
      <div className="contents" {...({ inert: infoOpen ? '' : undefined } as { inert?: string })}>
        <Conversation channelId={channelId} bot={bot} infoOpen={infoOpen} covered={covered} onToggleInfo={() => setInfoOpen(v => !v)} headerLead={headerLead} />
      </div>
      {infoOpen && (
        <InfoPanel
          channelId={channelId}
          bot={bot}
          onClose={() => setInfoOpen(false)}
          className="absolute bottom-0 right-0 top-0 z-10 w-full max-w-[340px] border-l border-border bg-bg-elevated shadow-lg"
        />
      )}
    </div>
  )
}
