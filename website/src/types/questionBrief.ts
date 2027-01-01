/**
 * The decision brief a waiting item can carry, so a person who opens it with no
 * context can decide. Every field is optional: an asker that sends none of them
 * gets the card it always got.
 *
 * `ask_question` cards carry the card-level `brief`, a question's `recommended`
 * (the exact label of one of its options) with `recommended_reason`, and an
 * option's `consequence`; the gateway caps and redacts each one like the card's
 * other text. Items of `GET /api/notifications/inbox` also carry `context`: what
 * the gateway read from the chat's transcript, with no model call.
 */

/** Card level: what led to the ask, and why only the person can decide it. */
export interface QuestionCardBrief {
  background?: string
  why_you?: string
}

/** Option level: what choosing it leads to, including what it commits the person to later. */
export interface QuestionOptionBrief {
  consequence?: string
  /** A browser step's card: what the desktop agent's panel shows in place of the description,
   *  nothing when empty. */
  short?: string
}

/** Question level: the option the asker recommends, and why. */
export interface QuestionRecommendation {
  recommended?: string
  recommended_reason?: string
}

/** One text the gateway read or capped, with whether it was cut to its cap. */
export interface InboxText {
  text: string
  truncated?: boolean
  /** On a chat's reply: the links the gateway does not let render live, as on the
   *  transcript's own row (`meta.link_blocks`). */
  link_blocks?: unknown
}

/** What the gateway read from a chat for an inbox item: the person's newest
 *  message, the agent's newest text before it stopped or asked (absent on a
 *  choice, whose reply is its brief), and the session summary's live intent when
 *  that feature is on and current. Each text says whether it was cut. */
export interface InboxItemContext {
  request?: InboxText
  last_reply?: InboxText
  intent?: { title?: InboxText; initial_intent?: InboxText; progress?: InboxText }
}

/** An inbox item's `brief` as the gateway sends it, per kind: a question's card
 *  brief (plain strings, capped when the card opened); a choice's whole reply; a
 *  note's body; an approval's purpose and its two options, whose English
 *  sentences the dashboard does not draw (it translates its own by `action`). */
export interface InboxServerBrief extends QuestionCardBrief {
  reply?: InboxText
  body?: InboxText
  options?: { action: string; label?: string; consequence?: string }[]
}
