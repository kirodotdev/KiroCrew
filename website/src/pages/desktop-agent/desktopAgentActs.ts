/**
 * What each control of a panel face does, as one name on its element: the same
 * name on every face that has the control, whatever its words, its place or its
 * language. While a new face waits for the window's room, the surface shows a
 * still copy of the last one over it, and a press on a copied control is its
 * live one's by this name (`DesktopAgentSurface`). A control with none, as a
 * card's answers, takes no press through a copy.
 */
const ACT_ATTR = 'data-desktop-agent-act'

/** *stop* the run; *stop-listening*, *stop-reading* the voice's; *pause*,
 *  *resume*; *new* chat; *send* the field's words;
 *  *use-voice*, *type* switch the input; *retry* the voice, *voice-settings*
 *  open its page; the icon's *ask* and *open*; *write* in the field; *hide* the panel; *leave-out* a chip. */
export type Act = 'stop' | 'stop-listening' | 'stop-reading' | 'pause' | 'resume' | 'new' | 'send' | 'use-voice' | 'type' | 'retry' | 'voice-settings' | 'ask' | 'open' | 'write' | 'hide' | 'leave-out'

/** The attribute that names what a control does, to spread on it. *of*: which
 *  words a send sends, so it is never another's. */
export const actAs = (act: Act, of?: string | number) => ({ [ACT_ATTR]: of === undefined ? act : `${act}:${of}` })

/** The name on *el*, or null. */
export const actOf = (el: Element): string | null => el.getAttribute(ACT_ATTR)

/** On the icon's grip (`IconGrip`), which reads the press that activated the panel itself. */
export const GRIP_ATTR = 'data-desktop-agent-grip'

/** Every control `actAs` names. */
export const ACTS = `[${ACT_ATTR}]`
