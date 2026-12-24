/**
 * Corner radius in px of the session composer in its multi-row shape. The
 * cards that sit on top of it (the feature tip, the folder suggestion and the
 * folder project hint) take the same value, so the stacked glass panes read as
 * one surface.
 */
export const COMPOSER_RADIUS = 16

/** Gap in px between the composer's edge and a notice row inside it: the row's
 *  `m-1.5` (chat-input/ComposerNotice.tsx). The row's corner is the composer's
 *  radius minus this gap, so the two corners share one centre. */
export const COMPOSER_NOTICE_GAP = 6
