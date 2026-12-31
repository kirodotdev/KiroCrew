/**
 * A failed read of what wakes the chat, with Retry. A read the popover made by itself, so it
 * steps aside while the connection banner shows (`ErrorNotice` `read`), its Retry with it.
 */
import { Btn } from '../ui'
import ErrorNotice from '../ErrorNotice'
import { i18nT } from '../../i18n/t'

/** `handoff` false where an unsaved draft sits beside it (the editor). */
export default function ReadNotice({ message, onRetry, testId, handoff = true }: { message: string; onRetry?: () => void; testId: string; handoff?: boolean }) {
  return (
    <ErrorNotice
      className="mb-3"
      read
      testId={testId}
      message={message}
      askAgent={handoff}
      actions={onRetry ? <Btn type="button" onClick={onRetry}>{i18nT('components.wakeupsList.retry')}</Btn> : undefined}
    />
  )
}
