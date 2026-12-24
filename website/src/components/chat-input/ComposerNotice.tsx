import type { HTMLAttributes } from 'react'

/** A notice row inside the composer's pane, drawn as the transcript's notice
 *  row is (pages/chat/NoticeCard.tsx): the solid card fill and a hairline ring.
 *  Solid, not glass: the composer is already a glass pane, and the row's text
 *  must keep its contrast whatever scrolls under the dock. The composer sets
 *  `--composer-notice-radius` to its own radius minus the row's 6px margin
 *  (`COMPOSER_NOTICE_GAP`), so the corners are concentric in both its shapes. */
export function ComposerNotice({ className = '', ...rest }: HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      {...rest}
      data-composer-notice=""
      className={`m-1.5 flex min-w-0 items-start gap-2 rounded-[var(--composer-notice-radius,10px)] bg-card px-3 py-2 text-[13px] leading-5 text-muted ring-1 ring-inset ring-border transition-[border-radius] duration-200 forced-colors:border ${className}`}
    />
  )
}
