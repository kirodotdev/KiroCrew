/**
 * A step chat's composer: the main chat's own composer (`ChatInput` under a
 * `Composer` root), so a reply to a step is written in the same box, with the
 * same send key, voice dictation, prompt optimizer, prompt stash and ↑ recall
 * of the person's earlier replies to this step. Its context shelf names the
 * step's agent as a label (a step runs the agent its recipe names) and carries
 * the main chat's model chip and picker, which change the model and effort of
 * the step's next turn (`useKasStepModelPicker`); a finished step, or one whose
 * models Kiro Agent has not reported, shows its model as a label. The chat's
 * other controls act on a chat session and are left out (kas-workflows.md,
 * "The dashboard UI").
 *
 * The composer area is the side panel's bottom bar: it spans the panel's
 * width with no line above it, as the main chat's composer has none, and
 * while it is shown the panel card runs to the window's bottom
 * (`PANEL_BOTTOM_BAR`), so the box sits level with the main chat's.
 *
 * It mounts under a slot key no chat carries (`kasStepComposerSlot`), so the
 * composer's store reads (the slot's approvals, queue and draft stash) find
 * nothing of the parent chat's, as the crew window does for a peer's session.
 */
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Bot, MessageSquareReply } from 'lucide-react'

import ChatInput from '../../ChatInput'
import ErrorNotice from '../../ErrorNotice'
import { STEP_REPLY_BOX } from '../../otherConversationBox'
import { Composer, type ComposerHandle, type ComposerVoiceOptions } from '../../../chat-core/composer/Composer'
import { effortLabel } from '../../../lib/effort'
import { useConnected } from '../../../hooks/useConnected'
import { i18nT } from '../../../i18n/t'
import { SlotProvider } from '../../../providers/SlotContext'
import type { KasStepTranscript } from '../../../api/client'
import { activeElementIsEditable } from '../../../utils/editableTarget'
import { isTouchDevice } from '../../../utils/isTouchDevice'
import { dropBlankKasStepDraft, kasStepComposerSlot, kasStepDraftText, registerKasStepBox, sendKasStepDraft, useKasStepDraft, writeKasStepDraft } from './kasStepDrafts'
import { useKasStepModelPicker } from './kasStepModelPicker'
import { useKasReplyToStep } from './useKasWorkflows'

/** The attribute that marks the step composer area as the side panel's bottom
 *  bar. The panel card (`SidePanel.tsx`) and the Workflows tab body
 *  (`ActivityViewer.tsx`) drop their bottom gap, border, rounding and padding
 *  while an element carrying it is inside them. */
export const PANEL_BOTTOM_BAR = 'data-panel-bottom-bar'

/** The step's agent, where the chat's agent chip sits: a label, not a picker. */
function AgentLabel({ agent }: { agent: string }) {
  const name = i18nT('components.chatInput.agent', { name: agent })
  return (
    <span className="inline-flex items-center gap-1.5 h-7 min-w-0 text-[12px] text-muted px-2.5" title={name} aria-label={name} data-testid="kas-composer-agent">
      <Bot size={13} className="shrink-0 opacity-70" aria-hidden="true" />
      <span className="truncate max-w-[160px]">{agent}</span>
    </span>
  )
}

/** The model and effort of a step that cannot change them, where the chat's model chip sits. */
function ModelLabel({ model, effort }: { model: string; effort: string | null }) {
  const name = effort
    ? `${i18nT('components.chatInput.model_2', { name: model })} · ${i18nT('components.reasoningEffortDropdown.reasoning_effort')}: ${effortLabel(effort)}`
    : i18nT('components.chatInput.model_2', { name: model })
  return (
    <span className="inline-flex items-center gap-1.5 h-7 min-w-0 text-[12px] text-muted px-2" title={name} aria-label={name} data-testid="kas-composer-model">
      <span className="truncate max-w-[180px]">{model}</span>
      {effort ? (
        <>
          <span className="opacity-30 select-none shrink-0" aria-hidden="true">·</span>
          <span className="opacity-60 shrink-0">{effortLabel(effort)}</span>
        </>
      ) : null}
    </span>
  )
}

/**
 * The composer at the bottom of the step's chat. It takes a reply only
 * while the step waits for one: Kiro Agent has no way to steer a step that is
 * not parked (a `session/prompt` on a running step would land as an unrelated
 * chat turn), so otherwise the box is locked and says why. The text belongs to
 * this step instance (`kasStepDrafts.ts`): it stays while the person looks at
 * another step, and while the box is locked. Mark done and Mark failed
 * (`actions`) are rows of the box's ⋯ menu, so the control row holds only the
 * main chat's own controls. While the step waits, a line over the box names the
 * step and its run: the main chat's box, which looks the same, is beside it.
 */
export function KasStepComposer({
  workflowId,
  nodeId,
  path,
  canReply,
  stepRunning,
  needsYou = false,
  needsApproval = false,
  opened = false,
  step,
  run,
  agent,
  model,
  effort,
  modelFields,
  replies,
  actions,
  actionsError,
}: {
  workflowId: string
  nodeId: string
  /** The step instance's runtime path; the reply goes to that instance. */
  path: string | null
  /** The step is parked for the person's next message. */
  canReply: boolean
  stepRunning: boolean
  /** The step waits on the person, and not for a reply: its open question is answered on the form above. */
  needsYou?: boolean
  /** A request of the step waits for an answer on its own card. */
  needsApproval?: boolean
  /** The person chose this step; false when the run's view picked it. */
  opened?: boolean
  /** The step's name as the steps tree shows it, which the box's placeholder names. */
  step: string
  /** The run's name, which the line over the box names with the step. */
  run: string
  /** The step's agent, for the shelf's label. */
  agent: string | null
  /** The step's model and effort from the run tree, for a step Kiro Agent has not reported on. */
  model: string | null
  effort: string | null
  /** The step session's model reading from its transcript: what it runs on and what it offers. */
  modelFields?: Pick<KasStepTranscript, 'model' | 'effort' | 'defaultEffort' | 'modelOptions' | 'effortOptions'>
  /** The person's earlier replies to this step, oldest first, for ↑ recall. */
  replies: readonly string[]
  /** Mark done / Mark failed, as rows of the composer's ⋯ menu. */
  actions?: ReactNode
  /** A failed Mark done / Mark failed and the marks' confirm, under the box. */
  actionsError?: ReactNode
}) {
  const reply = useKasReplyToStep(workflowId, nodeId, path)
  const slotKey = kasStepComposerSlot(workflowId, path ?? nodeId)
  const draft = useKasStepDraft(slotKey)
  // The prompt optimizer answers through the box it was asked in, which the person may
  // have left since. Its text then counts only while the draft is the one that box showed.
  const shownText = useRef(draft.text)
  shownText.current = draft.text
  const left = useRef(false)
  const setDraft = (text: string) => {
    if (left.current && kasStepDraftText(slotKey) !== shownText.current) return
    writeKasStepDraft(slotKey, text)
  }
  useEffect(() => {
    left.current = false
    return () => {
      left.current = true
      dropBlankKasStepDraft(slotKey)
    }
  }, [slotKey])
  const sentMessages = useMemo(() => replies.map(text => ({ text })), [replies])
  const connected = useConnected()
  // A reader who opened a waiting step lands in the box. The view that moved here by
  // itself and a caret already in another field keep theirs. Read once: the composer
  // focuses on a change of this key, and a step that parks while the person types
  // elsewhere must not take the focus from them.
  const [focusKey] = useState(() => (opened && canReply && !activeElementIsEditable() ? slotKey : null))
  // A running step takes a new model for its next turn; a parked one for the
  // turn the person's reply starts.
  const picker = useKasStepModelPicker({ workflowId, nodeId, path, slotKey, fields: modelFields, enabled: canReply || stepRunning })
  const shownModel = modelFields?.model ?? model
  const shownEffort = modelFields?.model ? (modelFields.effort ?? null) : effort

  const composerRef = useRef<ComposerHandle>(null)
  const send = async (): Promise<boolean> => {
    // As the main chat's send does: a streaming dictation stops first, or its next
    // words would go back into the box. Offline, the Send button is off as well.
    composerRef.current?.voice()?.disarmForSend()
    if (!canReply || !connected) return false
    picker.clearError()
    return sendKasStepDraft(slotKey, text => reply.mutateAsync(text))
  }
  // A dictation that ends as "Stop and send" sends as the Send button does.
  const sendRef = useRef(send)
  sendRef.current = send
  const voice = useMemo<ComposerVoiceOptions>(() => ({ onAutoSubmit: () => { void sendRef.current() } }), [])
  const barRef = useRef<HTMLDivElement>(null)
  useEffect(() => registerKasStepBox(slotKey, () => {
    // As every composer's own focus: on a touch screen it would open the keyboard.
    if (!isTouchDevice()) barRef.current?.querySelector<HTMLElement>('[data-composer-input]')?.focus()
  }), [slotKey])
  const lockedReason = !canReply
    ? i18nT(
        needsApproval
          ? 'apps.workflows.kas.composer_request_hint'
          : needsYou
            ? 'apps.workflows.kas.composer_question_hint'
            : stepRunning
              ? 'apps.workflows.kas.composer_running_hint'
              : 'apps.workflows.kas.composer_idle_hint',
      )
    : ''
  // The later of the two: a send clears the pick's failure. A failed reply reads
  // as the chat's own failed send; a refused model or effort pick as a failed
  // workflow request, the title the run's own controls give theirs.
  const error = picker.error ?? draft.error
  const errorTitle = picker.error
    ? i18nT('pages.overview.workflowLibrary.request_failed')
    : draft.error
      ? i18nT('pages.chatSidebar.needsMeCard.send_failed')
      : undefined

  return (
    // The last item of the step's chat column and the panel's bottom bar: the
    // chat scrolls above it, and the negative margin takes back the pane's
    // gutter, so the bar spans the panel and the composer's own side padding
    // places the box as the main chat's.
    <div
      ref={barRef}
      className="shrink-0 -mx-3 pt-1"
      data-testid="kas-step-reply"
      data-can-reply={canReply ? 'true' : 'false'}
      {...{ [PANEL_BOTTOM_BAR]: '', [STEP_REPLY_BOX]: '' }}
    >
      {canReply ? (
        <p className="m-0 px-4 pb-1.5 flex items-start gap-1.5 text-[12px] text-text" data-testid="kas-step-reply-target">
          <MessageSquareReply size={13} className="mt-[3px] shrink-0 text-accent" aria-hidden="true" />
          <span className="min-w-0 break-words line-clamp-2">{i18nT('apps.workflows.kas.composer_target', { step, run })}</span>
        </p>
      ) : null}
      {/* `relative`: the shelf's glass fade is drawn against this box. */}
      <div className="relative">
        <SlotProvider slotId={slotKey}>
          <Composer ref={composerRef} slotKey={slotKey} value={draft.text} onChange={setDraft} voice={voice}>
            <ChatInput
              value={draft.text}
              onChange={setDraft}
              onSend={send}
              disabled={!canReply || draft.sending}
              lockedPlaceholder={lockedReason}
              placeholder={i18nT('apps.workflows.kas.composer_placeholder_step', { step })}
              inputAriaLabel={i18nT('apps.workflows.kas.reply_label')}
              autoFocusKey={focusKey}
              connected={connected}
              sentMessages={sentMessages}
              // The chat's `/` commands and `$` skills run on the chat's own
              // send path; a step reply reaches Kiro Agent as written.
              typedCommandMenus={false}
              // A step's approvals are answered in the run view, not on a slot.
              slotApprovalChrome={false}
              agentBadge={agent ? <AgentLabel agent={agent} /> : undefined}
              {...picker.chipProps}
              modelBadge={!picker.chipProps && shownModel ? <ModelLabel model={shownModel} effort={shownEffort} /> : undefined}
              moreMenuRows={actions}
            />
          </Composer>
        </SlotProvider>
      </div>
      {picker.portal}
      <div className="px-3">
        {/* The text in a locked box covers the placeholder that says why. */}
        {lockedReason && draft.text ? (
          <p className="m-0 mt-1 text-[12px] text-muted" data-testid="kas-step-reply-hint">
            {lockedReason}
          </p>
        ) : null}
        {actionsError}
        {/* No hand-off: the reply draft in the box above is kept for another try,
            and a refused model pick leaves the chip on the model in force. */}
        <ErrorNotice title={errorTitle} message={error} variant="inline" className="mt-1" testId="kas-step-reply-error" />
      </div>
    </div>
  )
}
