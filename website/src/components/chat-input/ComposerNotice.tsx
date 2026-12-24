import type { HTMLAttributes } from 'react'

/** A notice row inside the composer's pane, in the style of the transcript's
 *  notice row (pages/chat/NoticeCard.tsx): the solid card fill with a hairline
 *  ring. Solid, never glass: the composer is already a glass pane, and the
 *  line's contrast must not depend on what scrolls under the dock. The composer
 *  sets `--composer-notice-radius` (its own radius minus the row's margin) for
 *  the shape it is in. */
export function ComposerNotice({ className = '', ...rest }: HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      {...rest}
      data-composer-notice=""
      className={`m-1.5 flex min-w-0 items-start gap-2 rounded-[var(--composer-notice-radius)] bg-card px-3 py-2 text-[13px] leading-5 text-muted ring-1 ring-inset ring-border forced-colors:border ${className}`}
    />
  )
}
