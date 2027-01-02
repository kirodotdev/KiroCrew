import { useCallback, useRef, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import MarkdownRenderer from '../MarkdownRenderer'
import MessageErrorBoundary from '../MessageErrorBoundary'
import { MoreBelowCue } from '../MoreBelowCue'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
import type { InboxBriefParts } from './inboxBriefModel'
import type { InboxText } from '../../types/questionBrief'

/** One labelled part of the brief. */
function Part({ label, part, children }: { label: string; part: string; children: ReactNode }) {
  return <section className="space-y-0.5" data-brief-part={part}>
    <h4 className="m-0 text-[11px] font-semibold text-muted">{label}</h4>
    <div className="text-[12.5px] text-text break-words">{children}</div>
  </section>
}

/** Said under a text the gateway cut to its cap: the rest is in the chat. */
function Shortened({ text }: { text: InboxText }) {
  const { t } = useTranslation()
  return text.truncated ? <p className="m-0 text-[11px] text-muted" data-testid="notification-inbox-brief-truncated">{t('components.notifications.notificationInbox.brief_truncated')}</p> : null
}

/** A plain text the gateway read, as written. */
function Plain({ text, muted = false }: { text: InboxText; muted?: boolean }) {
  return <>
    <p className={`m-0 whitespace-pre-wrap ${muted ? 'text-muted' : ''}`}>{text.text}</p>
    <Shortened text={text} />
  </>
}

/** A reply as the agent wrote it, through the product's sanitizing markdown
 *  renderer, code drawn read-only. */
function Markdown({ text }: { text: InboxText }) {
  return <div className="msg-content text-[12.5px] leading-relaxed">
    <MessageErrorBoundary rawContent={text.text}>
      <MarkdownRenderer content={text.text} blockedLinks={text.link_blocks} readOnlyCode />
    </MessageErrorBoundary>
    <Shortened text={text} />
  </div>
}

/**
 * The parts of an open row's decision brief that sit above its answer, in the
 * fixed order Background, Why you (Reason given for an approval). The options, the recommendation and each
 * option's consequence are the answer control's own (`QuestionCard`); an
 * approval's consequences sit under its buttons (`ApprovalConsequences`). Long
 * text scrolls inside the brief, and a "More below" cue says there is more.
 */
export function InboxBrief({ parts }: { parts: InboxBriefParts }) {
  const { t } = useTranslation()
  const [attachScroller, edges, , attachContent] = useScrollEdgesY<HTMLDivElement>()
  const scrollerRef = useRef<HTMLDivElement | null>(null)
  const bindScroller = useCallback((node: HTMLDivElement | null) => { scrollerRef.current = node; attachScroller(node) }, [attachScroller])
  const { background, context, reply, whyYou, whyMissing, statedReason } = parts
  const intent = context?.intent
  const intentLine = intent?.initial_intent ?? intent?.title
  const lastReply = reply ?? context?.last_reply
  const hasBackground = !!background || !!reply || !!context
  if (!hasBackground && !whyYou && !whyMissing) return null
  return <div className="mb-2.5" data-testid="notification-inbox-brief">
    {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- keyboard users must be able to scroll a long brief. */}
    <div ref={bindScroller} tabIndex={0} className="max-h-[36vh] overflow-y-auto space-y-2 pr-1 rounded-md focus-ring">
      <div ref={attachContent} className="space-y-2">
        {hasBackground && <Part label={t('components.notifications.notificationInbox.brief_background')} part="background">
          {background ? <p className="m-0 whitespace-pre-wrap">{background}</p> : <div className="space-y-1.5">
            {intentLine && <Plain text={intentLine} />}
            {intent?.progress && <Plain text={intent.progress} muted />}
            {context?.request && <div>
              <span className="text-[11px] text-muted">{t('components.notifications.notificationInbox.brief_you_asked')}</span>
              <Plain text={context.request} />
            </div>}
            {lastReply && <div>
              <span className="text-[11px] text-muted">{t('components.notifications.notificationInbox.brief_last_reply')}</span>
              <Markdown text={lastReply} />
            </div>}
          </div>}
        </Part>}
        {(whyYou || whyMissing) && <Part label={t(statedReason ? 'components.notifications.notificationInbox.brief_reason_given' : 'components.notifications.notificationInbox.brief_why_you')} part="why_you">
          <p className={`m-0 whitespace-pre-wrap ${whyYou ? '' : 'text-muted'}`}>{whyYou || t('commandCenter.purpose_missing')}</p>
        </Part>}
      </div>
    </div>
    {(edges.top || edges.bottom) && <MoreBelowCue visible={edges.bottom} testId="notification-inbox-brief-more" scrollerRef={scrollerRef} />}
  </div>
}

/** What Approve once and Reject once lead to, under the two buttons. Fixed
 *  sentences: an approval never carries a recommendation. */
export function ApprovalConsequences({ kind = 'once', sessionLabel = null }: {
  /** The words of a yes that covers more than this call (`sessionAllowLabel`): the
   *  one-call sentence is untrue of it, so its own sentence stands in its place. */
  sessionLabel?: string | null
  /** `once`: an approval decided with Approve once and Reject once. `request`: a
   *  local approval row, decided with Approve and Reject (`decideApprovalRow`):
   *  the waiting request goes ahead or is refused, and that is all either does. */
  kind?: 'once' | 'request'
} = {}) {
  const { t } = useTranslation()
  const sessionYes = sessionLabel ? <li>{t('components.notifications.notificationInbox.approve_session_leads_to', { button: sessionLabel })}</li> : null
  return <div className="mt-2" data-brief-part="consequences">
    <Part label={t('components.notifications.notificationInbox.brief_consequences')} part="consequences-body">
      <ul className="m-0 pl-4 space-y-0.5 text-muted">
        {kind === 'request' ? <>
          {sessionYes ?? <li>{t('components.notifications.notificationInbox.approve_request_leads_to')}</li>}
          <li>{t('components.notifications.notificationInbox.reject_request_leads_to')}</li>
        </> : <>
          {sessionYes ?? <li>{t('components.notifications.notificationInbox.approve_leads_to')}</li>}
          <li>{t('components.notifications.notificationInbox.reject_leads_to')}</li>
        </>}
      </ul>
    </Part>
  </div>
}
