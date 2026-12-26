import { i18nT } from '../i18n/t'
import { Btn } from './ui'

/** The files a too-large hint can send anyway, and where they go: the slot
 *  they were picked in (null on the main chat page before any chat exists),
 *  or the folder the Files panel drops them into. */
export interface UploadAnywayOffer<Target = string> {
  files: File[]
  target: Target
}

/** The "Upload anyway" button under a too-large hint. Pressing it sends the
 *  same files once, past the configured limit; it changes no setting. */
export function UploadAnywayButton({ onClick, testId }: { onClick: () => void; testId?: string }) {
  return (
    <Btn type="button" className="mt-1.5" data-testid={testId} onClick={onClick}>
      {i18nT('pages.chatPage.upload_anyway')}
    </Btn>
  )
}
