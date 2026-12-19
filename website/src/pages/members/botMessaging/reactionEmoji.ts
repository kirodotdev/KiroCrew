/**
 * The emoji each Bot messaging reaction name stands for. A reaction is user
 * content, not an interface icon (owner decision on #54437): the stored reaction
 * value is drawn as the emoji it names. The declaration carries the emoji-icon
 * gate's `emoji-ok:` marker (``scripts/check_emoji_icons.py``): here the emoji is
 * the data, and the rest of this file stays in the gate's scope.
 *
 * A Map, not an object: a stored reaction named `constructor` or `__proto__`
 * must find no glyph, never an inherited property.
 */
export const REACTION_EMOJI: ReadonlyMap<string, string> = new Map([['thumbs-up', '👍'], ['eyes', '👀'], ['tada', '🎉'], ['thanks', '🙏']]) // emoji-ok: reaction set is user content (owner decision on #54437)
