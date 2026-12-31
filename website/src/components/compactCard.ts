/**
 * The look of a compact card's buttons, as the desktop agent's panel draws a
 * card: pills that take `Btn`'s look and change only their size, shape and
 * border. `CARD_BUTTON` (28 pt) answers an approval; `CARD_BUTTON_SM` (24 pt)
 * holds a question's choices and answers and a security rule's answers.
 * `CARD_BUTTON_TONE` is the border and words of a pill that is not the
 * primary one. `CARD_FOCUS` marks where the focus goes on a card, and
 * `CARD_ROOT` the card itself.
 */
export const CARD_BUTTON = 'h-7 min-h-7 rounded-full px-3 py-0 text-[13px] font-medium'
export const CARD_BUTTON_SM = 'min-h-6 rounded-full px-2.5 py-0.5 text-[12px] font-medium'
export const CARD_BUTTON_TONE = 'border-border-strong text-text-strong'

/** Marks the part of a compact card that takes the keys when another control
 *  in a card that stays leaves with them (`useFocusCarry.ts`): an answer that
 *  commits nothing, the approval's Deny or a question's choices, never Allow
 *  or Submit. Spread it on that element; `CARD_FOCUS_SELECTOR` finds it. */
export const CARD_FOCUS = { 'data-card-focus': '' } as const
export const CARD_FOCUS_SELECTOR = '[data-card-focus]'

/** Marks a compact card's own element, one per request, so a control of it
 *  that changed its row is still found in the same card. */
export const CARD_ROOT = { 'data-card-root': '' } as const
export const CARD_ROOT_SELECTOR = '[data-card-root]'
