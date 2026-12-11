/**
 * Which chat sends end a browser step waiting on that chat's live view.
 *
 * The rule: a waiting step ends only on the person's own words sent to that chat
 * as a reply -- typed, spoken, or a reply chip or card Start they press inside
 * that chat, and the Needs-me quick reply, which is typed for that chat. Text the
 * person did not write as that reply does not end it: an app's text, an armed
 * auto-send, a one-click Start, a link that opens the chat and sends. Ending a
 * step never allows it, so a send that does not end one loses nothing: the
 * panel stays and the person can still press.
 *
 * Every dashboard send names itself with one `ChatSend`, and `ENDS_WAITING_STEPS`
 * holds its answer; `captureBrowserStepsAtSend` reads it. Nothing the gateway
 * receives on its own (a channel message, a scheduled job's notice, a nudge, a
 * bot's message) can end a step: only this client posts the release.
 */
export type ChatSend =
  // The main composer: typed Send or Enter, a voice endpoint, a reply chip, an
  // answer typed on a question card, the chat's document comments.
  | 'composer'
  | 'composer_steer'
  // A card's Start pressed in the chat (an isolated send that reports its own failure).
  | 'card_start'
  // An app's text launched into the chat (an isolated send that reports nothing).
  | 'app_text'
  // Text the routed chat sends by itself: a `?autoSend=1` link, a command-palette
  // send, a staged pending input, a follow-up card's one-click Start, a channel
  // challenge link, the retry of a send made before any chat was open.
  | 'armed_auto_send'
  | 'pane_send'
  | 'pane_steer'
  | 'pane_card_answer'
  | 'needs_me_reply'
  // Sends into a chat from elsewhere, or not a reply to it.
  | 'broadcast'
  | 'attention_card_answer'
  | 'worker_question_answer'
  | 'member_document_comments'
  | 'member_goal_message'
  | 'dashboard_card_reply'
  | 'artifact_companion'
  | 'request_feature'
  | 'app_sdk'
  | 'app_seed'
  | 'browser_handback_note'
  | 'side_question'
  | 'sign_in_sentence'

export const ENDS_WAITING_STEPS: Readonly<Record<ChatSend, boolean>> = {
  composer: true,
  composer_steer: true,
  card_start: true,
  app_text: false,
  armed_auto_send: false,
  pane_send: true,
  pane_steer: true,
  pane_card_answer: true,
  needs_me_reply: true,
  broadcast: false,
  attention_card_answer: false,
  worker_question_answer: false,
  member_document_comments: false,
  member_goal_message: false,
  dashboard_card_reply: false,
  artifact_companion: false,
  request_feature: false,
  app_sdk: false,
  app_seed: false,
  browser_handback_note: false,
  side_question: false,
  sign_in_sentence: false,
}

/** Whether *send* ends the browser steps waiting on its chat. */
export function endsWaitingSteps(send: ChatSend): boolean {
  return ENDS_WAITING_STEPS[send]
}
