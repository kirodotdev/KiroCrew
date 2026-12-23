/** Bottom fade for a model list whose last visible row would otherwise be cut
 *  mid-line by whatever sits under it -- the list ends at the effort block's
 *  top border, and a half row against that border read as overlap. The
 *  gradient ends at a third of full opacity, not at nothing: a row that faded
 *  out completely read as no row at all, and a reader took the model below it
 *  for filtered out. Apply only while `useScrollEdgesY` reports content below
 *  the fold: a fade on a list that is fully visible dims a real last row for
 *  nothing. Shared with ChatPane's picker, which renders the same list, and
 *  every other scroller that cues hidden content below. A module of its own,
 *  so a lazy chunk (the app guide) takes it without the model picker. */
export const MORE_BELOW_MASK =
  '[mask-image:linear-gradient(to_bottom,black_calc(100%-20px),color-mix(in_srgb,black_35%,transparent))] [-webkit-mask-image:linear-gradient(to_bottom,black_calc(100%-20px),color-mix(in_srgb,black_35%,transparent))]'
