/** The mark on a session or folder that other people can open: one glyph for what
 *  you share and for what was shared with you. */
import { Share2 } from 'lucide-react'
import { i18nT } from '../i18n/t'

export default function SharedMark({ size = 10, testId }: { size?: number; testId?: string }) {
  const label = i18nT('components.share.shared')
  return (
    <span className="inline-flex shrink-0 items-center text-muted" role="img" aria-label={label} title={label} data-testid={testId}>
      <Share2 size={size} aria-hidden />
    </span>
  )
}
