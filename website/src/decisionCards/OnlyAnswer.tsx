/** What a card's one answer does, over the button that sends it (`CardActions`): to read, not to pick. */
import { PictureFace, effectInk, pictureGrid, pictureTile, says } from './AnswerChoice'
import type { DecisionAnswer } from '../api/decisionCards'

/** The picture and the words a card's one answer has beside its name, which stands on its button alone. */
export function OnlyAnswer({ answer, picture }: { answer: DecisionAnswer; picture?: string }) {
  if (answer.has_picture) return <div className={pictureGrid(1)}><div className={`${pictureTile(false)} border text-[13px]`}><PictureFace src={picture} name={null} hint={says(answer)} /></div></div>
  if (!says(answer)) return null
  return <p data-testid="decision-answer-effect" className={`m-0 shrink-0 text-[13px] ${effectInk} break-words`}>{says(answer)}</p>
}
