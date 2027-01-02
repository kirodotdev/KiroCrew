/** The attribute of the box a workflow step's reply is written in (`KasStepComposer`). */
export const STEP_REPLY_BOX = 'data-step-reply-input'

/**
 * The boxes on a chat's page that write to another conversation than the chat's: the
 * Side Chat's and a workflow step's. Both are the chat's own composer, so both carry
 * `data-composer-input`. A lookup of the chat's box skips them, and a chord that answers
 * for the chat does nothing while the person types in one.
 */
export const OTHER_CONVERSATION_BOX = '[data-side-chat-input], [data-step-reply-input]'
