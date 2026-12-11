import { errMessage } from '../../../utils/thunkError'

/** A notice's lines: its title, then the reason when one is known; with none, the
 *  title is its one line (an ErrorNotice shows nothing without a message). */
export function noticeText(title: string, error: unknown): { title?: string; message: string } {
  const reason = errMessage(error)
  return reason ? { title, message: reason } : { message: title }
}
